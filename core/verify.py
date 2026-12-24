"""Match tradelines across reports, diff fields, judge each case, escalate."""
import json, difflib, calendar, datetime as dt
from . import db, cases, diagnosis, ml
from .parser import CARDS

FIELDS = ["dpd", "overdue", "balance", "status", "ownership", "dispute_status"]

def norm(name):
    return "".join(ch for ch in name.lower().replace("bank", "").replace("ltd", "") if ch.isalnum())

def match(old, accounts):
    """Returns (account or None, needs_confirmation)."""
    key = lambda a: (norm(a["lender"]), a["last4"], a["type"], a["opened"])
    for a in accounts:
        if key(a) == key(old):
            return a, False
    best, score = None, 0
    for a in accounts:
        s = difflib.SequenceMatcher(None, norm(a["lender"]), norm(old["lender"])).ratio()
        if s > 0.6 and a["opened"] == old["opened"] and abs(a["limit"] - old["limit"]) <= 0.1 * max(old["limit"], 1):
            if s > score:
                best, score = a, s
    return best, best is not None

def diff(old, new):
    return {f: [old.get(f), new.get(f)] for f in FIELDS if old.get(f) != new.get(f)}

def reporting_dates(start, end):
    """RBI reference dates (9, 16, 23, month end) after start, up to end."""
    out, d = [], start + dt.timedelta(days=1)
    while d <= end:
        if d.day in (9, 16, 23) or d.day == calendar.monthrange(d.year, d.month)[1]:
            out.append(d)
        d += dt.timedelta(days=1)
    return out

def cycles_elapsed(action_date, today):
    """Reference dates whose 4-day incremental submission window (5 days for month-end) has passed."""
    return sum(1 for d in reporting_dates(action_date, today) if (today - d).days >= (5 if d.day > 23 else 4))

def judge(case, report, profile=None):
    """Returns (outcome, detail). Outcomes: confirmed, partial, contradicted, stale, unmatched."""
    profile = profile or {}
    acted = case.get("action_date")
    as_of = report.get("as_of") or ""
    if not acted or as_of <= acted:
        return "stale", "Report is not newer than your action"
    t, accounts = case["type"], report["accounts"]
    since = (dt.date.fromisoformat(as_of) - dt.date.fromisoformat(acted)).days
    if t == "MANY_ENQUIRIES":
        new = [e for e in report.get("enquiries", []) if e["date"] > acted]
        if new:
            return "contradicted", f"{len(new)} new enquiries since you committed"
        return ("confirmed", "No new enquiries") if since >= 30 else ("stale", "Needs 30 days without enquiries")
    if t == "AFFORDABILITY":
        m = diagnosis.metrics(report, profile, dt.date.fromisoformat(as_of))
        ok = m["dsr"] <= 40 and m["overdue"] == 0
        return ("confirmed" if ok else "partial"), f"Repayments are {m['dsr']}% of income"
    if t == "THIN_FILE":
        before = case["features"]["n_accounts"]
        live = [a for a in accounts if a["status"] == "active"]
        return ("confirmed", "New account is reported") if len(live) > before else ("stale", "No new account yet")
    old = case["baseline_account"]
    new, fuzzy = match(old, accounts)
    if t == "DUPLICATE":
        twins = [a for a in accounts if (norm(a["lender"]), a["type"], a["opened"], a["limit"]) ==
                 (norm(old["lender"]), old["type"], old["opened"], old["limit"])]
        if not twins:
            return "unmatched", "Account not found in the new report"
        return ("confirmed", "Only one copy remains") if len(twins) == 1 else ("stale", "Still listed more than once")
    if case.get("confirmed_match"):
        chosen = next((a for a in accounts if a["id"] == case["confirmed_match"]), None)
        if chosen:
            new, fuzzy = chosen, False
    if new is None:
        if t == "NOT_MINE" and not any(a["last4"] == old["last4"] for a in accounts):
            return "confirmed", "Account no longer appears"
        return "unmatched", "Account not found in the new report"
    if fuzzy:
        return "unmatched", f"Confirm that {new['lender']} ..{new['last4']} is the same account"
    if t == "NOT_MINE":
        moved = new["ownership"] == "not_mine" and old["ownership"] != "not_mine"
        return ("confirmed", "Marked as not yours") if moved else ("stale", "Account is still listed")
    if t == "WRONGLY_ACTIVE":
        return ("confirmed", "Shown as closed") if new["status"] == "closed" else ("stale", "Still shown active")
    if t == "ADVERSE_STATUS":
        if new["status"] == "closed" and new["overdue"] == 0:
            return "confirmed", "Closed with nothing overdue"
        return ("partial", "Overdue amount fell") if new["overdue"] < old["overdue"] else ("stale", "No change yet")
    if t == "MISSED_PAYMENT":
        if new["overdue"] == 0 and new["dpd"] == 0:
            return "confirmed", "Nothing overdue"
        if new["overdue"] > old["overdue"] or new["dpd"] > old["dpd"]:
            return "contradicted", "Overdue position is worse"
        return ("partial", "Overdue amount fell") if new["overdue"] < old["overdue"] else ("stale", "No change yet")
    before = diagnosis.pct(old["balance"], old["limit"])
    after = diagnosis.pct(new["balance"], new["limit"])
    detail = f"Utilisation {before:.0f}% to {after:.0f}%"
    if new["limit"] and after <= 30:
        return "confirmed", detail
    return ("partial" if after < before else "contradicted" if after > before else "stale"), detail

STAGES = ["Wait for two reporting dates", "Send proof to the lender", "Raise a bureau dispute",
          "After 30 days, go to the RBI Ombudsman"]

def apply(uid, report, profile):
    """Judge every case waiting on the bureau and move it accordingly."""
    results = []
    for c in cases.for_user(uid, True):
        if c["state"] not in ("AWAITING_BUREAU", "ESCALATED"):
            continue
        was = c["state"]
        outcome, detail = judge(c, report, profile)
        c["outcome"], c["outcome_detail"] = outcome, detail
        old = c.get("baseline_account") or {}
        new = match(old, report["accounts"])[0] if old else None
        c["diff"] = diff(old, new) if new else {}
        c.pop("pending_match", None)
        if outcome == "unmatched" and new:
            c["pending_match"] = new["id"]
        if outcome == "confirmed":
            cases.move(c, "VERIFIED", "system", f"report {report['as_of']}: {detail}")
            c["verified_on"] = report["as_of"]
            cases.move(c, "CLOSED", "system", "verified", close_reason="achieved")
            db.q("update events set done=1 where uid=? and case_id=?", uid, c["id"])
        elif c["state"] == "AWAITING_BUREAU":
            if outcome == "contradicted":
                cases.move(c, "REPLAN", "system", detail)
                cases.move(c, "PLAN_READY", "system")
                cases.move(c, "AWAITING_USER", "system")
            elif outcome in ("partial", "stale") and c.get("action_date") and cycles_elapsed(
                    dt.date.fromisoformat(c["action_date"]), dt.date.fromisoformat(report["as_of"])) >= 2:
                cases.move(c, "ESCALATED", "system", detail)
                db.notify(uid, f"{c['title']}: no full update after two reporting dates. Follow up with the lender.")
        if outcome in ("confirmed", "contradicted") or (c["state"] == "ESCALATED" and was == "AWAITING_BUREAU"):
            ml.log_outcome(uid, c, outcome, cycles_elapsed(dt.date.fromisoformat(c["action_date"]), dt.date.fromisoformat(report["as_of"])) if c.get("action_date") else 0)
        cases.save(c)
        results.append({"title": c["title"], "outcome": outcome, "detail": detail})
    return results
