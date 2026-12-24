"""Explainable rules: metrics, problems, severity, risk band. No official score is ever calculated."""
import datetime as dt
from .parser import CARDS

# title, category, impact, fixable, expected time, what it means, what happens if ignored
INFO = {
    "MISSED_PAYMENT": ("Overdue payment", "behaviour", 95, True, "1-2 reporting updates after payment",
        "A lender is reporting money past its due date.", "Days past due keep rising and the account may be written off."),
    "HIGH_UTILISATION": ("High card utilisation", "behaviour", 70, True, "1-2 reporting updates",
        "You are using a large share of your card limit.", "It keeps signalling dependence on credit and interest adds up."),
    "NOT_MINE": ("Account that is not yours", "data error", 90, True, "Up to 30 days after a dispute",
        "The report shows an account you say you never opened.", "Someone else's debt stays on your record. It may be identity misuse."),
    "DUPLICATE": ("Duplicate account", "data error", 60, True, "Up to 30 days after a dispute",
        "The same loan appears more than once.", "Your debt looks larger than it is."),
    "WRONGLY_ACTIVE": ("Closed account shown active", "data error", 55, True, "Up to 30 days after a dispute",
        "You closed this account but it is still reported as open.", "Lenders will count it against your obligations."),
    "ADVERSE_STATUS": ("Settled or written-off account", "behaviour", 80, True, "Several reporting updates",
        "An account was not repaid in full.", "Many lenders reject applications while this is shown."),
    "MANY_ENQUIRIES": ("Too many recent applications", "behaviour", 40, True, "Fades over several months",
        "Several lenders checked your report recently.", "Further applications look like credit hunger."),
    "THIN_FILE": ("Thin or no credit history", "structural", 45, True, "6 months or more",
        "There is too little history to judge you.", "Unsecured credit will stay hard to get."),
    "AFFORDABILITY": ("Repayments strain your income", "affordability", 75, True, "Depends on your budget",
        "A large part of your income goes to repayments.", "A single surprise expense can cause a missed payment."),
}

def pct(a, b):
    return round(100 * a / b, 1) if b else 0.0

def months_between(start, end):
    if not start:
        return 0
    s = dt.date.fromisoformat(start)
    return max(0, (end.year - s.year) * 12 + end.month - s.month)

def metrics(report, profile, today):
    accts = report.get("accounts", [])
    live = [a for a in accts if a["status"] == "active" and a["ownership"] != "not_mine"]
    cards = [a for a in live if a["type"] in CARDS]
    enq = [e for e in report.get("enquiries", []) if e["date"]]
    age = lambda e: (today - dt.date.fromisoformat(e["date"])).days
    income = profile.get("income", 0)
    emis = sum(a["emi"] for a in live) or profile.get("existing_emis", 0)
    emis += sum(a["balance"] * 0.05 for a in cards)  # assumed 5% minimum due on cards
    opened = [months_between(a["opened"], today) for a in accts if a["opened"]]
    return {
        "utilisation": pct(sum(a["balance"] for a in cards), sum(a["limit"] for a in cards)),
        "per_card": {a["id"]: pct(a["balance"], a["limit"]) for a in cards},
        "overdue": sum(a["overdue"] for a in accts if a["ownership"] != "not_mine"),
        "max_dpd": max([a["dpd"] for a in live] or [0]),
        "enquiries_6m": sum(1 for e in enq if 0 <= age(e) <= 183),
        "age_months": max(opened, default=0),
        "accounts": len(live),
        "dsr": pct(emis, income),
    }

def diagnose(report, profile, claims, today):
    """Problems sorted by impact. claims maps account id -> the user's dispute type."""
    m = metrics(report, profile, today)
    out = []
    def add(kind, evidence, a=None, amount=0):
        title, category, impact, fixable, time, meaning, ignored = INFO[kind]
        out.append({"type": kind, "account_id": a["id"] if a else "", "lender": a["lender"] if a else "",
                    "amount": int(round(amount)), "evidence": evidence, "title": title, "category": category,
                    "impact_score": impact, "severity": "HIGH" if impact >= 70 else "MEDIUM" if impact >= 45 else "LOW",
                    "fixable": fixable, "expected_time": time, "meaning": meaning, "if_ignored": ignored})
    for a in report.get("accounts", []):
        name = f"{a['lender']} ..{a['last4']}"
        claim = claims.get(a["id"])
        if claim in ("NOT_MINE", "DUPLICATE", "WRONGLY_ACTIVE") or a["ownership"] == "not_mine":
            kind = claim or "NOT_MINE"
            if not (kind == "WRONGLY_ACTIVE" and a["status"] != "active"):
                add(kind, f"{name} flagged by you or the report", a, a["balance"])
            continue
        if a["status"] in ("settled", "written_off"):
            add("ADVERSE_STATUS", f"{name} is {a['status'].replace('_', ' ')}", a, a["overdue"] or a["balance"])
        elif a["overdue"] > 0 or a["dpd"] > 0:
            add("MISSED_PAYMENT", f"{name}: Rs {a['overdue']:,.0f} overdue, {a['dpd']} days", a, a["overdue"])
        u = m["per_card"].get(a["id"], 0)
        if u > 30:
            add("HIGH_UTILISATION", f"{name} is at {u:.0f}% of limit", a, a["balance"] - 0.3 * a["limit"])
    if m["enquiries_6m"] >= 3:
        add("MANY_ENQUIRIES", f"{m['enquiries_6m']} enquiries in 6 months")
    if m["accounts"] == 0 or m["age_months"] < 6:
        add("THIN_FILE", f"{m['accounts']} active accounts, {m['age_months']} months of history")
    if m["dsr"] > 40:
        add("AFFORDABILITY", f"Repayments are {m['dsr']}% of income")
    return sorted(out, key=lambda p: -p["impact_score"])

def risk_band(problems):
    top = max([p["impact_score"] for p in problems], default=0)
    return "critical" if top >= 90 else "high risk" if top >= 70 else "watchlist" if top else "healthy"
