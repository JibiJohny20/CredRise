from core import db, progress
from .conftest import acct, report
from .test_progress import snap


def test_unseal_rejects_garbage_with_valueerror():
    for bad in ("", "not json", "enc:xyz", None):
        try:
            db.unseal(bad)
            assert False
        except ValueError:
            pass
        assert db.try_unseal(bad) is None


def test_repair_unconfirms_unreadable_rows_only(uid):
    snap(uid, report([acct()], "2026-10-01"), 1)
    db.insert("snapshots", uid=uid, as_of="2026-11-01", source="t", data="garbage", confirmed=1, baseline=0, created=db.now())
    assert db.repair_snapshots() == [2]
    assert [r["id"] for r in db.q("select id from snapshots where confirmed=1")] == [1]


def test_series_skips_bad_rows(uid):
    snap(uid, report([acct()], "2026-10-01"), 1)
    db.insert("snapshots", uid=uid, as_of="2026-11-01", source="t", data="", confirmed=1, baseline=0, created=db.now())
    assert len(progress.series(uid)) == 1
