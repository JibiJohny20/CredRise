import pytest
from core import ml, db
from .conftest import acct, report
from .test_progress import snap


def test_rules_are_default():
    assert ml.version() == "rules-v1"
    assert ml.risk_probability({"utilisation": 90}) is None
    assert ml.time_to_improve({}, "THIN_FILE") == 6 and ml.time_to_improve({}, "HIGH_UTILISATION") == 2


def test_real_training_refused_with_too_few_rows():
    res = ml.train(ml.synthetic_rows(100), synthetic=False)
    assert res["trained"] is False and "500" in res["reason"]


def test_synthetic_model_trains_but_is_never_served():
    res = ml.train(ml.synthetic_rows(1500), synthetic=True)
    assert res["trained"] and res["auc"] > 0.6 and res["synthetic"]
    assert ml.version().startswith("synthetic-")
    assert ml.risk_probability({"utilisation": 95, "max_dpd": 60}) is None


def test_real_model_is_served_and_monotone():
    ml._state.update(model=None, version="rules-v1", meta={})
    res = ml.train(ml.synthetic_rows(1500), synthetic=False)
    assert res["trained"]
    hi = ml.risk_probability({"utilisation": 95, "max_dpd": 60, "enquiries_6m": 6, "dsr": 60})
    lo = ml.risk_probability({"utilisation": 5, "max_dpd": 0, "enquiries_6m": 0, "dsr": 10})
    assert hi > lo
    ml._state.update(model=None, version="rules-v1", meta={})


def test_single_class_labels_rejected():
    rows = [(f, 0) for f, _ in ml.synthetic_rows(50)]
    assert not ml.train(rows, synthetic=True)["trained"]


def test_psi_detects_drift():
    base = [float(i) for i in range(100)]
    assert ml.psi(base, base) < 0.01
    assert ml.psi(base, [v + 60 for v in base]) > 0.25


def test_training_rows_from_snapshots(uid):
    snap(uid, report([acct()], "2026-10-01"), 1)
    snap(uid, report([acct(dpd=30, overdue=100)], "2026-12-01"))
    rows = ml.risk_training_rows()
    assert len(rows) == 1 and rows[0][1] == 1


def test_outcome_stats_gated_by_sample_size(make_case):
    c = make_case()
    for _ in range(29):
        ml.log_outcome(1, c, "confirmed", 2)
    assert ml.time_to_improve({}, "HIGH_UTILISATION") == 2 and ml.action_uplift("HIGH_UTILISATION") == {}
    ml.log_outcome(1, c, "confirmed", 3)
    assert ml.action_uplift("HIGH_UTILISATION") == {0: 1.0}


def test_verify_logs_outcome(make_case, uid):
    from core import verify
    from .conftest import to_bureau
    to_bureau(make_case())
    verify.apply(uid, report([acct(balance=10000)]), {})
    rows = ml.outcome_rows()
    assert len(rows) == 1 and rows[0]["outcome"] == "confirmed"
