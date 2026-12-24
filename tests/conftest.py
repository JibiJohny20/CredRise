import datetime as dt, json, sys, pathlib
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from core import db, cases, parser, adapters

TODAY = dt.date(2026, 12, 24)

@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "today", lambda: TODAY)
    db.init()
    yield

@pytest.fixture
def uid():
    return db.insert("users", name="T", email="t@x.in", phone="9000000000", pw="x", verified=1, created=db.now())

def acct(**kw):
    base = dict(lender="HDFC Bank", last4="1234", type="credit_card", opened="2024-01-01", status="active",
                ownership="individual", balance=42500, limit=50000, overdue=0, dpd=0, emi=0, date_reported="2026-12-01")
    base.update(kw)
    return parser.normalise(base, 0)

def report(accounts, as_of="2026-12-24", enquiries=()):
    return {"as_of": as_of, "bureau": "CIBIL", "score": None, "personal": {}, "accounts": list(accounts),
            "enquiries": list(enquiries)}

def problem(kind="HIGH_UTILISATION", a=None, amount=27500):
    a = a or acct()
    return {"type": kind, "account_id": a["id"], "lender": a["lender"], "amount": amount, "impact_score": 70,
            "title": "t", "evidence": "e"}

FEATS = {"n_accounts": 2, "utilisation": 85, "max_dpd": 0, "enquiries_6m": 0, "age_months": 24, "dsr": 20, "income": 60000}

@pytest.fixture
def make_case(uid):
    def _make(kind="HIGH_UTILISATION", a=None, **kw):
        a = a or acct()
        cid = cases.create(uid, problem(kind, a), a, 1, FEATS, {"income": 60000})
        c = cases.load(cid)
        c.update(features=FEATS, baseline_account=a, **kw)
        cases.plan(c, a, {"income": 60000})
        cases.save(c)
        return c
    return _make

def to_bureau(c, action_date="2026-12-01"):
    cases.move(c, "SCHEDULED", "user", "commit")
    cases.move(c, "IN_PROGRESS", "user")
    db.insert("proofs", case_id=c["id"], name="r.pdf", path="x", ts=db.now())
    cases.move(c, "AWAITING_BUREAU", "user", "done")
    c["action_date"] = action_date
    cases.save(c)
    return cases.load(c["id"])
