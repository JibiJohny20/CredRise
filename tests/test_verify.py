import datetime as dt
import pytest
from core import cases, db, verify
from .conftest import acct, report, to_bureau

D = dt.date


@pytest.mark.parametrize("act,today,n", [
    (D(2026, 12, 1), D(2026, 12, 13), 1),
    (D(2026, 12, 1), D(2026, 12, 10), 0),
    (D(2026, 12, 1), D(2026, 12, 21), 2),
    (D(2026, 12, 1), D(2027, 1, 5), 4),
    (D(2026, 12, 9), D(2026, 12, 12), 0),
])
def test_cycles_elapsed(act, today, n):
    assert verify.cycles_elapsed(act, today) == n


def test_reporting_dates_include_month_end():
    ds = verify.reporting_dates(D(2026, 12, 24), D(2027, 1, 10))
    assert ds == [D(2026, 12, 31), D(2027, 1, 9)]


def test_match_exact_key_ignores_bank_suffix():
    old = acct(lender="HDFC Bank")
    new, fuzzy = verify.match(old, [acct(lender="HDFC Ltd")])
    assert new and not fuzzy


def test_match_fuzzy_needs_confirmation():
    old = acct(last4="1234")
    new, fuzzy = verify.match(old, [acct(last4="9999", limit=51000)])
    assert new and fuzzy


def test_match_none_when_limit_differs_a_lot():
    assert verify.match(acct(), [acct(last4="9999", limit=90000)]) == (None, False)


def test_diff_only_lists_changes():
    assert verify.diff(acct(balance=10), acct(balance=5)) == {"balance": [10, 5]}


def test_stale_when_report_not_newer(make_case):
    c = to_bureau(make_case(), "2026-12-24")
    assert verify.judge(c, report([acct()], "2026-12-24"))[0] == "stale"


def test_stale_without_action_date(make_case):
    c = make_case()
    assert verify.judge(c, report([acct()]))[0] == "stale"


@pytest.mark.parametrize("balance,outcome", [(14000, "confirmed"), (30000, "partial"), (42500, "stale"), (48500, "contradicted")])
def test_utilisation_outcomes(make_case, balance, outcome):
    c = to_bureau(make_case())
    assert verify.judge(c, report([acct(balance=balance)]))[0] == outcome


def test_missed_payment_confirmed(make_case):
    a = acct(type="personal_loan", overdue=6200, dpd=30, limit=150000)
    c = to_bureau(make_case("MISSED_PAYMENT", a))
    assert verify.judge(c, report([acct(type="personal_loan", limit=150000)]))[0] == "confirmed"


@pytest.mark.parametrize("overdue,dpd,outcome", [(3000, 30, "partial"), (6200, 30, "stale"), (12400, 60, "contradicted")])
def test_missed_payment_other_outcomes(make_case, overdue, dpd, outcome):
    a = acct(type="personal_loan", overdue=6200, dpd=30, limit=150000)
    c = to_bureau(make_case("MISSED_PAYMENT", a))
    r = report([acct(type="personal_loan", limit=150000, overdue=overdue, dpd=dpd)])
    assert verify.judge(c, r)[0] == outcome


def test_wrongly_active(make_case):
    c = to_bureau(make_case("WRONGLY_ACTIVE"))
    assert verify.judge(c, report([acct(status="closed")]))[0] == "confirmed"
    assert verify.judge(c, report([acct()]))[0] == "stale"


def test_not_mine_removed_or_marked(make_case):
    a = acct(ownership="not_mine")
    c = to_bureau(make_case("NOT_MINE", a))
    assert verify.judge(c, report([acct(lender="Other", last4="0000")]))[0] == "confirmed"
    marked = acct(ownership="not_mine")
    assert verify.judge(c, report([marked]))[0] == "stale"


def test_duplicate(make_case):
    a = acct()
    c = to_bureau(make_case("DUPLICATE", a))
    assert verify.judge(c, report([a, acct(last4="5678")]))[0] == "stale"
    assert verify.judge(c, report([a]))[0] == "confirmed"
    assert verify.judge(c, report([acct(lender="Zed", last4="1")]))[0] == "unmatched"


def test_adverse_status(make_case):
    a = acct(status="settled", overdue=5000)
    c = to_bureau(make_case("ADVERSE_STATUS", a))
    assert verify.judge(c, report([acct(status="closed")]))[0] == "confirmed"
    assert verify.judge(c, report([acct(status="settled", overdue=2000)]))[0] == "partial"


def test_unmatched_when_account_missing(make_case):
    c = to_bureau(make_case())
    assert verify.judge(c, report([acct(lender="Zed", last4="0001", limit=9)]))[0] == "unmatched"


def test_fuzzy_match_asks_for_confirmation(make_case):
    c = to_bureau(make_case())
    out, detail = verify.judge(c, report([acct(last4="9999", balance=1000)]))
    assert out == "unmatched" and "Confirm" in detail


def test_confirmed_match_overrides_fuzzy(make_case):
    c = to_bureau(make_case())
    new = acct(last4="9999", balance=1000)
    c["confirmed_match"] = new["id"]
    assert verify.judge(c, report([new]))[0] == "confirmed"


def test_enquiries_contradicted_and_confirmed(make_case, uid):
    p = {"type": "MANY_ENQUIRIES", "account_id": "", "lender": "", "amount": 0, "impact_score": 40}
    c = cases.load(cases.create(uid, p, {}, 1, {"n_accounts": 1}, {}))
    c.update(features={"n_accounts": 1}, baseline_account={})
    cases.plan(c, {}, {})
    c = to_bureau(c, "2026-11-01")
    assert verify.judge(c, report([], "2026-12-24"))[0] == "confirmed"
    assert verify.judge(c, report([], "2026-12-24", [{"date": "2026-12-10", "lender": "X"}]))[0] == "contradicted"
    assert verify.judge(c, report([], "2026-11-20"))[0] == "stale"


def test_apply_verifies_and_closes(make_case, uid):
    c = to_bureau(make_case())
    res = verify.apply(uid, report([acct(balance=10000)]), {})
    assert res[0]["outcome"] == "confirmed"
    c = cases.load(c["id"])
    assert c["state"] == "CLOSED" and c["close_reason"] == "achieved" and c["verified_on"] == "2026-12-24"
    states = [h["too"] for h in cases.history(c["id"])]
    assert states[-2:] == ["VERIFIED", "CLOSED"]
    assert "balance" in c["diff"]


def test_apply_contradicted_replans(make_case, uid):
    c = to_bureau(make_case())
    verify.apply(uid, report([acct(balance=49000)]), {})
    assert cases.load(c["id"])["state"] == "AWAITING_USER"


def test_apply_escalates_after_two_cycles(make_case, uid):
    c = to_bureau(make_case(), "2026-12-01")
    verify.apply(uid, report([acct()], "2026-12-21"), {})
    assert cases.load(c["id"])["state"] == "ESCALATED"


def test_apply_does_not_escalate_before_two_cycles(make_case, uid):
    c = to_bureau(make_case(), "2026-12-01")
    verify.apply(uid, report([acct()], "2026-12-10"), {})
    assert cases.load(c["id"])["state"] == "AWAITING_BUREAU"


def test_apply_ignores_cases_not_waiting(make_case, uid):
    make_case()
    assert verify.apply(uid, report([acct()]), {}) == []


def test_apply_keeps_pending_match(make_case, uid):
    c = to_bureau(make_case())
    verify.apply(uid, report([acct(last4="9999")]), {})
    assert cases.load(c["id"]).get("pending_match") == acct(last4="9999")["id"]
