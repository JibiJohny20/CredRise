"""Progress analysis: trends across confirmed reports, on-time streaks, dispute clocks. No official score is computed."""
import datetime as dt
from . import db, diagnosis

def series(uid, profile=None):
    """One point per confirmed report, oldest first."""
    out = []
    for s in db.q("select * from snapshots where uid=? and confirmed=1 order by as_of, id", uid):
        r = db.try_unseal(s["data"])
        if not r:
            continue
        m = diagnosis.metrics(r, profile or {}, dt.date.fromisoformat(r["as_of"]))
        out.append({"as_of": r["as_of"], "score": r.get("score"), "utilisation": m["utilisation"],
                    "overdue": m["overdue"], "max_dpd": m["max_dpd"], "enquiries_6m": m["enquiries_6m"],
                    "baseline": bool(s["baseline"])})
    return out

def delta(points):
    """Baseline versus latest."""
    if len(points) < 2:
        return None
    a, b = points[0], points[-1]
    keys = ("score", "utilisation", "overdue", "max_dpd", "enquiries_6m")
    return {k: (None if a[k] is None or b[k] is None else round(b[k] - a[k], 1)) for k in keys}

def on_time_streak(history):
    """History is a list of monthly days-past-due codes, newest first. Streak = leading zeros."""
    n = 0
    for h in history or []:
        if int(h) != 0:
            break
        n += 1
    return n

def streaks(report):
    live = [a for a in report["accounts"] if a["status"] == "active" and a["ownership"] != "not_mine"]
    per = {a["id"]: on_time_streak(a.get("history")) for a in live}
    return {"per_account": per, "best": max(per.values(), default=0), "worst": min(per.values(), default=0)}

MILESTONES = (3, 6, 12, 24)

def milestone(streak):
    return max((m for m in MILESTONES if streak >= m), default=None)

def dispute_clock(case, today):
    """Days left in the 30-day lender window after the user logs an acknowledgement."""
    start = case.get("dispute_date")
    if not start:
        return None
    used = (today - dt.date.fromisoformat(start)).days
    return {"days_used": used, "days_left": max(0, 30 - used), "overdue": used > 30,
            "next_step": "Escalate to the bureau, then the RBI Ombudsman" if used > 30 else "Wait for the lender reply"}
