import pytest
from core import cases, db
from .conftest import acct, problem, FEATS, to_bureau


def test_create_ends_in_awaiting_user(make_case):
    c = make_case()
    assert c["state"] == "AWAITING_USER"
    assert [h["too"] for h in cases.history(c["id"])] == ["TRIAGED", "PLAN_READY", "AWAITING_USER"]


def test_plan_attaches_rule_model_and_verify_rule(make_case):
    c = make_case()
    assert c["rule_id"] == "rule:HIGH_UTILISATION:v1"
    assert c["model_version"] == "rules-v1"
    assert c["verify_rule"] == "balance <= 30% of limit"
    assert c["action"]["deadline"] and c["why"]


def test_create_is_idempotent_for_open_case(uid, make_case):
    c = make_case()
    a = acct()
    assert cases.create(uid, problem(a=a), a, 2, FEATS, {}) == c["id"]


def test_declined_case_is_not_reopened(uid, make_case):
    c = make_case()
    cases.move(c, "CLOSED", "user", "no", close_reason="declined")
    a = acct()
    assert cases.create(uid, problem(a=a), a, 2, FEATS, {}) == c["id"]


def test_achieved_case_can_be_reopened(uid, make_case):
    c = make_case()
    cases.move(c, "CLOSED", "system", "ok", close_reason="achieved")
    a = acct()
    assert cases.create(uid, problem(a=a), a, 2, FEATS, {}) != c["id"]


def test_enquiry_case_cools_down_for_six_months(uid):
    p = {"type": "MANY_ENQUIRIES", "account_id": "", "lender": "", "amount": 0, "impact_score": 40}
    cid = cases.create(uid, p, {}, 1, FEATS, {})
    c = cases.load(cid)
    c.update(verified_on="2026-10-01")
    cases.save(c)
    cases.move(c, "CLOSED", "system", "v", close_reason="achieved")
    assert cases.create(uid, p, {}, 2, FEATS, {}) == cid


@pytest.mark.parametrize("frm,to", [("AWAITING_USER", "VERIFIED"), ("AWAITING_USER", "AWAITING_BUREAU"),
                                     ("AWAITING_USER", "IN_PROGRESS")])
def test_illegal_transitions_rejected(make_case, frm, to):
    c = make_case()
    assert c["state"] == frm
    with pytest.raises(cases.TransitionError):
        cases.move(c, to, "user")


def test_closed_is_terminal(make_case):
    c = make_case()
    cases.move(c, "CLOSED", "user", "x", close_reason="declined")
    with pytest.raises(cases.TransitionError):
        cases.move(c, "SCHEDULED", "user")


def test_closing_requires_reason(make_case):
    c = make_case()
    with pytest.raises(cases.TransitionError, match="reason"):
        cases.move(c, "CLOSED", "user")


def test_awaiting_bureau_requires_proof(make_case):
    c = make_case()
    cases.move(c, "SCHEDULED", "user")
    cases.move(c, "IN_PROGRESS", "user")
    with pytest.raises(cases.TransitionError, match="proof"):
        cases.move(c, "AWAITING_BUREAU", "user")


def test_enquiry_case_needs_no_proof(uid):
    p = {"type": "MANY_ENQUIRIES", "account_id": "", "lender": "", "amount": 0, "impact_score": 40}
    c = cases.load(cases.create(uid, p, {}, 1, FEATS, {}))
    for s in ("SCHEDULED", "IN_PROGRESS", "AWAITING_BUREAU"):
        cases.move(c, s, "user")
    assert c["state"] == "AWAITING_BUREAU"


def test_user_cannot_verify(make_case):
    c = to_bureau(make_case())
    with pytest.raises(cases.TransitionError, match="report comparison"):
        cases.move(c, "VERIFIED", "user", "trust me")


def test_system_verify_needs_evidence(make_case):
    c = to_bureau(make_case())
    with pytest.raises(cases.TransitionError):
        cases.move(c, "VERIFIED", "system")
    cases.move(c, "VERIFIED", "system", "report diff")
    assert c["state"] == "VERIFIED"


def test_failed_transition_does_not_write_log(make_case):
    c = make_case()
    n = len(cases.history(c["id"]))
    with pytest.raises(cases.TransitionError):
        cases.move(c, "VERIFIED", "system", "x")
    assert len(cases.history(c["id"])) == n


def test_log_records_actor_and_evidence(make_case):
    c = make_case()
    cases.move(c, "SCHEDULED", "user", "commitment")
    last = cases.history(c["id"])[-1]
    assert (last["frm"], last["too"], last["actor"], last["evidence"]) == ("AWAITING_USER", "SCHEDULED", "user", "commitment")


def test_save_and_load_roundtrip_keeps_state_columns(make_case):
    c = make_case()
    c["note"] = "hello"
    cases.save(c)
    r = cases.load(c["id"])
    assert r["note"] == "hello" and r["state"] == "AWAITING_USER"


def test_load_enforces_ownership(uid, make_case):
    c = make_case()
    assert cases.load(c["id"], uid + 99) is None
    assert cases.load(c["id"], uid)


def test_alternative_cycles_options(make_case):
    c = make_case()
    first = c["action"]["text"]
    cases.plan(c, c["baseline_account"], {}, 1)
    assert c["action"]["text"] != first and c["option"] == 1
    cases.plan(c, c["baseline_account"], {}, 3)
    assert c["option"] == 0


def test_open_only_filter_and_ordering(uid, make_case):
    a = make_case()
    b = make_case("MISSED_PAYMENT", acct(lender="Bajaj", last4="7788", overdue=6200, dpd=30))
    cases.move(a, "CLOSED", "user", "x", close_reason="declined")
    assert [c["id"] for c in cases.for_user(uid, True)] == [b["id"]]
    assert cases.for_user(uid)[-1]["state"] == "CLOSED"
