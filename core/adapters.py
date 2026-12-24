"""External integrations. All are SIMULATED; swap these for real providers."""
import datetime as dt
from .parser import normalise

def send_otp(channel, address, code):
    """Email/SMS gateway stub: the demo shows the code on screen."""
    return {"channel": channel, "to": address, "code": code, "simulated": True}

def fetch_report(today):
    """Authorised bureau connection stub returning a sample report."""
    return sample_report(today, "baseline")

def create_mandate(account_id, amount, day):
    return {"mandate_id": f"SIM-UPI-{account_id}-{day}", "amount": amount, "day": day, "status": "simulated"}

def llm_extract(text):
    """LLM extraction hook for unknown layouts. Return a report dict, or None. Output must always go through the
    user confirmation screen before it is trusted."""
    return None

def llm_rewrite(text):
    """LLM hook. No provider configured, so the deterministic text is returned."""
    return text

def sample_report(today, stage="baseline", anchor=None):
    """Synthetic person. 'improved' shows paid dues, 'worse' shows a relapse."""
    d = lambda days: ((anchor or today) - dt.timedelta(days=days)).isoformat()
    def acct(lender, last4, kind, opened_days, **kw):
        base = dict(lender=lender, last4=last4, type=kind, opened=d(opened_days), status="active",
                    ownership="individual", date_reported=today.isoformat(), dispute_status="none",
                    history="0 0 0 0 0 0")
        base.update(kw)
        return base
    accts = [
        acct("HDFC Bank", "1234", "credit_card", 900, balance=42500, limit=50000, due_day=12, statement_day=25, apr=42),
        acct("Bajaj Finance", "7788", "personal_loan", 500, balance=96000, limit=150000, emi=6200, overdue=6200,
             dpd=30, due_day=5, apr=18, history="30 0 0 0 0 0"),
        acct("Axis Bank", "4455", "credit_card", 400, balance=9000, limit=60000, due_day=18, statement_day=2, apr=40),
        acct("QuickCash NBFC", "9001", "personal_loan", 200, balance=18000, limit=25000, emi=2100, due_day=10,
             apr=28, ownership="not_mine"),
    ]
    enquiries = [{"date": d(20), "lender": "QuickCash NBFC"}, {"date": d(45), "lender": "ICICI Bank"},
                 {"date": d(70), "lender": "IDFC First"}]
    score = 648
    if stage == "improved":
        accts[0]["balance"] = 14000
        accts[1].update(overdue=0, dpd=0, balance=89800, history="0 30 0 0 0 0")
        accts = accts[:3]
        score = 691
    if stage == "worse":
        accts[0]["balance"] = 48500
        accts[1].update(overdue=12400, dpd=60, history="60 30 0 0 0 0")
        score = 619
    return {"as_of": today.isoformat(), "bureau": "CIBIL", "score": score, "personal": {"name": "Demo User"},
            "accounts": [normalise(a, i) for i, a in enumerate(accts)], "enquiries": enquiries}