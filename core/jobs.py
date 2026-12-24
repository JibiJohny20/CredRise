"""Event queue (stands in for Redis/Celery): reminders, alerts, check-ins, escalation, retention."""
import json, os, datetime as dt
from . import db, cases, verify, actions

def schedule(uid, kind, due, msg, case_id=0, **payload):
    payload["msg"] = msg
    body = json.dumps(payload, sort_keys=True)
    if not db.one("select 1 from events where uid=? and case_id=? and kind=? and due=? and payload=?",
                  uid, case_id, kind, due.isoformat(), body):
        db.insert("events", uid=uid, case_id=case_id, kind=kind, due=due.isoformat(), payload=body)

def drop(uid, kinds, case_id=None):
    for k in kinds:
        if case_id is None:
            db.q("update events set done=1 where uid=? and kind=?", uid, k)
        else:
            db.q("update events set done=1 where uid=? and kind=? and case_id=?", uid, k, case_id)

def account_reminders(uid, a, after):
    """Due-date reminders at 7/3/1 days, a same-day grace alert, and statement-date reminders."""
    name = f"{a['lender']} ..{a['last4']}"
    if a["due_day"]:
        due = actions.next_day_of_month(after, a["due_day"])
        for n in (7, 3, 1, 0):
            when = due - dt.timedelta(days=n)
            if when >= after:
                text = f"{name}: due today. A late mark can take months to recover from." if n == 0 else \
                    f"{name}: payment due on {due:%d %b}. Pay now to protect your on-time record."
                schedule(uid, "due", when, text, account=a["id"], due_date=due.isoformat())
    if a["statement_day"] and a["type"] in ("credit_card", "secured_card"):
        stmt = actions.next_day_of_month(after, a["statement_day"])
        when = max(after, stmt - dt.timedelta(days=3))
        schedule(uid, "statement", when, f"{name}: statement on {stmt:%d %b}. Keep the balance under 30% of limit.",
                 account=a["id"], due_date=stmt.isoformat())

def on_report(uid, report, m):
    drop(uid, ["due", "statement"])
    for a in report["accounts"]:
        if a["status"] == "active" and a["ownership"] != "not_mine":
            account_reminders(uid, a, db.today())
    for a in report["accounts"]:
        u = m["per_card"].get(a["id"], 0)
        level = next((x for x in (75, 50, 30) if u > x), None)
        if level:
            db.notify(uid, f"{a['lender']} ..{a['last4']} has crossed {level}% utilisation ({u:.0f}%).")
    if not db.one("select 1 from events where uid=? and kind='checkin' and done=0", uid):
        schedule(uid, "checkin", db.today() + dt.timedelta(days=7), "Weekly credit health check-in")

def on_commit(c):
    due = dt.date.fromisoformat(c["action"]["deadline"])
    for n in (7, 3, 1):
        when = due - dt.timedelta(days=n)
        if when >= db.today():
            schedule(c["uid"], "action", when, f"{c['action']['text']} by {due:%d %b}.", c["id"])
    schedule(c["uid"], "missed", due + dt.timedelta(days=1), "Action deadline passed", c["id"])

def on_completed(c):
    drop(c["uid"], ["action", "missed"], c["id"])
    d = db.today() + dt.timedelta(days=14)
    schedule(c["uid"], "review", d, "Upload a fresh report so this action can be verified", c["id"])
    schedule(c["uid"], "stuck", d + dt.timedelta(days=1), "Case stuck", c["id"])

def weekly(uid):
    open_cases = [c for c in cases.for_user(uid, True)]
    if not open_cases:
        return
    top = open_cases[0]
    db.notify(uid, f"Weekly check-in: {len(open_cases)} open case(s). Next step: {top['action']['text']}.")

def replan(c):
    """Deadline missed: offer a fresh plan instead of leaving the case stuck."""
    cases.move(c, "REPLAN", "system", "deadline passed")
    cases.move(c, "PLAN_READY", "system")
    u = db.one("select * from users where id=?", c["uid"])
    cases.plan(c, c.get("baseline_account") or {}, {**json.loads(u["profile"] or "{}"), "goal": u["goal"]}, c.get("option", 0))
    cases.move(c, "AWAITING_USER", "system")
    cases.save(c)
    db.notify(c["uid"], f"Recovery plan: {c['action']['text']}. A missed date can be recovered from.")

def expire_files():
    """Deletes raw report files older than the retention period the user chose."""
    for s in db.q("select s.id, s.file_path, s.created, c.retention_days d from snapshots s "
                  "join consents c on c.uid=s.uid and c.withdrawn_at is null where s.file_path!=''"):
        if (db.today() - dt.date.fromisoformat(s["created"][:10])).days > s["d"]:
            remove_file(s["id"], s["file_path"])

def remove_file(sid, path):
    if os.path.exists(path):
        os.remove(path)
    db.q("update snapshots set file_path='' where id=?", sid)

def erase_files(uid):
    for s in db.q("select id, file_path from snapshots where uid=? and file_path!=''", uid):
        remove_file(s["id"], s["file_path"])

def run_due():
    n = 0
    for e in db.q("select * from events where done=0 and due<=? order by due, id", db.today().isoformat()):
        db.q("update events set done=1 where id=?", e["id"])
        n += 1
        msg = json.loads(e["payload"])["msg"]
        c = cases.load(e["case_id"]) if e["case_id"] else None
        if e["kind"] == "checkin":
            weekly(e["uid"])
            schedule(e["uid"], "checkin", db.today() + dt.timedelta(days=7), msg)
        elif e["kind"] == "missed":
            if c and c["state"] in ("SCHEDULED", "IN_PROGRESS"):
                replan(c)
        elif e["kind"] in ("review", "stuck", "dispute30"):
            if c and c["state"] in ("AWAITING_BUREAU", "ESCALATED"):
                db.notify(e["uid"], msg if e["kind"] != "stuck" else "No verified change yet. Upload a fresh report.")
                if e["kind"] == "stuck":
                    db.admin_task(e["uid"], "stuck case", f"case {c['id']}")
        else:
            db.notify(e["uid"], msg)
    expire_files()
    return n
