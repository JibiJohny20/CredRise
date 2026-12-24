import datetime as dt
from core import db, progress
from .conftest import acct, report


def snap(uid, rep, baseline=0):
    db.insert("snapshots", uid=uid, as_of=rep["as_of"], source="t", data=db.seal(rep), confirmed=1, baseline=baseline, created=db.now())


def test_series_and_delta(uid):
    r1 = report([acct(balance=42500)], "2026-10-01"); r1["score"] = 648
    r2 = report([acct(balance=10000)], "2026-12-01"); r2["score"] = 691
    snap(uid, r2); snap(uid, r1, 1)
    pts = progress.series(uid)
    assert [p["as_of"] for p in pts] == ["2026-10-01", "2026-12-01"]
    d = progress.delta(pts)
    assert d["score"] == 43 and d["utilisation"] < 0


def test_delta_needs_two_points(uid):
    snap(uid, report([acct()]))
    assert progress.delta(progress.series(uid)) is None


def test_streak_and_milestone():
    assert progress.on_time_streak([0, 0, 0, 30, 0]) == 3
    assert progress.on_time_streak([30, 0]) == 0
    assert progress.on_time_streak([]) == 0
    assert progress.milestone(7) == 6 and progress.milestone(2) is None


def test_streaks_ignore_disputed_accounts():
    r = report([acct(history="0 0 0 0"), acct(last4="9", ownership="not_mine", history="30")])
    assert progress.streaks(r)["best"] == 4


def test_dispute_clock():
    c = {"dispute_date": "2026-12-01"}
    assert progress.dispute_clock(c, dt.date(2026, 12, 11))["days_left"] == 20
    assert progress.dispute_clock(c, dt.date(2027, 1, 5))["overdue"]
    assert progress.dispute_clock({}, dt.date(2026, 12, 11)) is None
