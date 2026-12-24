import time
from core import db, security

REAL_TODAY = db.today


def test_throttle_blocks_after_limit():
    assert all(security.throttle("k", 3) for _ in range(3))
    assert not security.throttle("k", 3)


def test_throttle_keys_are_independent_and_clearable():
    for _ in range(3):
        security.throttle("a", 3)
    assert security.throttle("b", 3)
    security.clear("a")
    assert security.throttle("a", 3)


def test_throttle_window_expires():
    for _ in range(2):
        security.throttle("w", 2, window=1)
    assert not security.throttle("w", 2, window=1)
    time.sleep(1.1)
    assert security.throttle("w", 2, window=1)


def test_otp_expiry(monkeypatch):
    security.otp_issue(1)
    assert security.otp_fresh(1)
    real = time.time()
    monkeypatch.setattr(time, "time", lambda: real + security.OTP_TTL + 5)
    assert not security.otp_fresh(1)


def test_demo_clock_offset_ignored_outside_demo(monkeypatch):
    import datetime as dt
    db.set_meta("clock_offset", 35)
    monkeypatch.delenv("CP_DEMO", raising=False)
    assert REAL_TODAY() == dt.date.today()
    monkeypatch.setenv("CP_DEMO", "1")
    assert REAL_TODAY() == dt.date.today() + dt.timedelta(days=35)


def test_seal_roundtrip_and_legacy_plain():
    obj = {"a": [1, 2], "b": "x"}
    s = db.seal(obj)
    assert s.startswith("enc:") and "a" not in s[4:10]
    assert db.unseal(s) == obj
    assert db.unseal('{"a": 1}') == {"a": 1}


def test_env_key_is_used(monkeypatch):
    from cryptography.fernet import Fernet
    k = Fernet.generate_key().decode()
    monkeypatch.setenv("CP_DATA_KEY", k)
    assert db.unseal(db.seal({"z": 1})) == {"z": 1}
    assert not (db.DATA / "data.key").exists()
