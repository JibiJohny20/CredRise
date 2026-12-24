"""Case-management state machine with guards and a full evidence trail."""
import json, datetime as dt
from . import db, actions, ml

STATES = ["DETECTED", "TRIAGED", "PLAN_READY", "AWAITING_USER", "SCHEDULED", "IN_PROGRESS",
          "AWAITING_BUREAU", "VERIFIED", "ESCALATED", "CLOSED", "REPLAN"]
ALLOWED = {
    "DETECTED": {"TRIAGED"}, "TRIAGED": {"PLAN_READY"}, "PLAN_READY": {"AWAITING_USER"},
    "AWAITING_USER": {"SCHEDULED", "CLOSED", "PLAN_READY"},
    "SCHEDULED": {"IN_PROGRESS", "REPLAN", "CLOSED"}, "IN_PROGRESS": {"AWAITING_BUREAU", "REPLAN"},
    "AWAITING_BUREAU": {"VERIFIED", "ESCALATED", "REPLAN"},
    "ESCALATED": {"AWAITING_BUREAU", "VERIFIED", "CLOSED"}, "REPLAN": {"PLAN_READY"},
    "VERIFIED": {"CLOSED"}, "CLOSED": set(),
}

class TransitionError(Exception):
    pass

def load(case_id, uid=None):
    r = db.one("select * from cases where id=?", case_id)
    if not r or (uid is not None and r["uid"] != uid):
        return None
    c = dict(r)
    c.update(json.loads(c.pop("data")))
    return c

def for_user(uid, open_only=False):
    rows = db.q("select id from cases where uid=? order by id", uid)
    out = [load(r["id"]) for r in rows]
    if open_only:
        out = [c for c in out if c["state"] != "CLOSED"]
    return sorted(out, key=lambda c: (c["state"] == "CLOSED", -c.get("rank", 0)))

def save(c):
    skip = {"id", "uid", "type", "account_id", "state", "close_reason", "created", "updated"}
    db.q("update cases set data=?, updated=? where id=?",
         json.dumps({k: v for k, v in c.items() if k not in skip}), db.now(), c["id"])

def move(c, to, actor, evidence="", close_reason=None):
    frm = c["state"]
    if to not in ALLOWED[frm]:
        raise TransitionError(f"{frm} -> {to} is not allowed")
    if to == "AWAITING_BUREAU" and frm == "IN_PROGRESS" and c["type"] != "MANY_ENQUIRIES" and not db.one("select 1 from proofs where case_id=?", c["id"]):
        raise TransitionError("Attach proof of the action first")
    if to == "VERIFIED" and (actor != "system" or not evidence):
        raise TransitionError("Only a report comparison can verify a case")
    if to == "CLOSED" and not close_reason:
        raise TransitionError("Closing needs a reason")
    db.q("update cases set state=?, close_reason=? where id=?", to, close_reason, c["id"])
    db.insert("case_log", case_id=c["id"], frm=frm, too=to, actor=actor, ts=db.now(), evidence=evidence)
    c["state"], c["close_reason"] = to, close_reason

def plan(c, account, profile, option=0):
    opts = actions.options(c, account, db.today(), profile)
    c["option"] = option % len(opts)
    c["action"] = opts[c["option"]]
    c["alternatives"] = len(opts) - 1
    base, why = actions.rank(c, c["action"], db.today())
    c["rank"], c["why"] = base, why
    c["model_version"] = ml.version()
    c["rule_id"] = f"rule:{c['type']}:v1"
    c["verify_rule"] = actions.VERIFY_RULE[c["type"]]
    c["est_updates"] = ml.time_to_improve(c["features"], c["type"])
    c["dispute_success"] = None

def create(uid, problem, account, snapshot_id, features, profile, relapse=False):
    for r in db.q("select id from cases where uid=? and type=? and account_id=? order by id desc",
                  uid, problem["type"], problem["account_id"]):
        c = load(r["id"])
        # old enquiries stay on the report for 6 months, so do not reopen a verified case for them
        cooling = c["type"] == "MANY_ENQUIRIES" and c.get("verified_on") and \
            (db.today() - dt.date.fromisoformat(c["verified_on"])).days < 183
        if c["state"] != "CLOSED" or c["close_reason"] == "declined" or cooling:
            return c["id"]
    data = {k: v for k, v in problem.items() if k not in ("type", "account_id")}
    data.update(snapshot_id=snapshot_id, features=features, baseline_account=account, relapse=relapse)
    cid = db.insert("cases", uid=uid, type=problem["type"], account_id=problem["account_id"], state="DETECTED",
                    data=json.dumps(data), created=db.now(), updated=db.now())
    c = load(cid)
    for state in ("TRIAGED", "PLAN_READY", "AWAITING_USER"):
        move(c, state, "system")
    return cid

def history(cid):
    return db.q("select * from case_log where case_id=? order by id", cid)
