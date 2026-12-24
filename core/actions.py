"""Action library, next-best-action ranking, repayment planners, what-if, dispute drafts."""
import copy, datetime as dt, calendar
from .parser import CARDS
from . import diagnosis

DISPUTES = ("NOT_MINE", "DUPLICATE", "WRONGLY_ACTIVE")

def next_day_of_month(today, day):
    day = max(1, min(31, int(day or 1)))
    y, m = today.year, today.month
    for _ in range(2):
        d = dt.date(y, m, min(day, calendar.monthrange(y, m)[1]))
        if d > today:
            return d
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return d

def options(p, account, today, profile):
    """Primary action first, then alternatives. Each has text, method, amount, deadline, cost, effort (1-5)."""
    amt = p["amount"]
    lender = p["lender"] or "the lender"
    d = lambda n: (today + dt.timedelta(days=n)).isoformat()
    def act(text, method, deadline, cost=0, effort=2):
        return {"text": text, "method": method, "deadline": deadline, "cost": round(cost), "effort": effort}
    t = p["type"]
    if t == "MISSED_PAYMENT":
        return [act(f"Pay the overdue Rs {amt:,} to {lender}", "UPI / netbanking, then set autopay", d(5), amt, 2),
                act(f"Ask {lender} for a restructured repayment plan and get it in writing", "Call or email lender", d(10), 0, 4)]
    if t == "HIGH_UTILISATION":
        stmt = next_day_of_month(today, account.get("statement_day") or 25)
        deadline = max(today + dt.timedelta(days=1), stmt - dt.timedelta(days=2)).isoformat()
        return [act(f"Pay Rs {amt:,} on your {lender} card before the statement date", "Part payment", deadline, amt, 2),
                act(f"Pay Rs {amt // 2:,} now and Rs {amt - amt // 2:,} next cycle", "Two part payments", deadline, amt // 2, 2),
                act(f"Request a limit increase from {lender} without a hard enquiry, and stop new spends", "Lender app", d(14), 0, 3)]
    if t in DISPUTES:
        return [act(f"Raise a dispute with {lender} and the bureau", "Dispute letter with documents", d(7), 0, 3)]
    if t == "ADVERSE_STATUS":
        return [act(f"Pay the remaining Rs {amt:,} and ask {lender} for a no-dues certificate and status update", "Written request", d(30), amt, 4),
                act(f"Agree a written instalment plan with {lender}", "Negotiation", d(30), 0, 4)]
    if t == "MANY_ENQUIRIES":
        return [act("Make no new loan or card applications for 90 days", "Commitment", d(90), 0, 1)]
    if t == "THIN_FILE":
        return [act("Open one secured card against a fixed deposit and keep use under 30%", "Bank application", d(30), 10000, 3),
                act("Take a small secured loan and set autopay on the EMI", "Bank application", d(30), 0, 3)]
    return [act("Cut expenses or extend tenure so repayments fall below 40% of income", "Budget review", d(30), 0, 4)]

def rank(p, action, today):
    days = (dt.date.fromisoformat(action["deadline"]) - today).days
    urgency = 1.0 if days <= 7 else 0.8 if days <= 30 else 0.6
    if p["type"] == "MISSED_PAYMENT":
        urgency = 1.2
    cost_penalty = min(20, action["cost"] / 2000)
    effort_penalty = 3 * action["effort"]
    score = p["impact_score"] * urgency - cost_penalty - effort_penalty
    why = (f"impact {p['impact_score']} x urgency {urgency} - cost penalty {cost_penalty:.0f}"
           f" - effort penalty {effort_penalty}")
    return round(score, 1), why

VERIFY_RULE = {
    "MISSED_PAYMENT": "overdue == 0 and dpd == 0",
    "HIGH_UTILISATION": "balance <= 30% of limit",
    "NOT_MINE": "account removed or marked not yours",
    "DUPLICATE": "only one copy of the account remains",
    "WRONGLY_ACTIVE": "status is closed",
    "ADVERSE_STATUS": "status is closed with nothing overdue",
    "MANY_ENQUIRIES": "no new enquiries for 30 days",
    "THIN_FILE": "a new active account is reported",
    "AFFORDABILITY": "repayments <= 40% of income and nothing overdue",
}

_DOCS = ["Copy of the credit report with the entry marked", "ID proof"]
CHECKLIST = {
    "NOT_MINE": _DOCS + ["Written statement that you never opened the account", "Police or cyber complaint if you suspect misuse"],
    "DUPLICATE": _DOCS + ["Loan statement showing there is only one account"],
    "WRONGLY_ACTIVE": _DOCS + ["Closure letter or no-dues certificate"],
}
REASON = {"NOT_MINE": "I did not open this account", "DUPLICATE": "this account is listed more than once",
          "WRONGLY_ACTIVE": "I have closed this account but it is shown as active"}

def dispute_letter(c, name, account, today, kind):
    ref = f"{account.get('lender', 'the lender')} account ending {account.get('last4', '----')}"
    to = {"lender": f"The Grievance Officer, {account.get('lender', 'Lender')}",
          "bureau": "The Dispute Team, Credit Information Company",
          "ombudsman": "The RBI Ombudsman"}[kind]
    ask = "Please investigate, correct the record and confirm in writing."
    if kind == "ombudsman":
        ask = ("I raised this on ________ (reference ________) and it is not resolved after 30 days. "
               "Please direct correction and consider compensation under RBI rules.")
    return (f"{today:%d %b %Y}\n\nTo: {to}\n\nSubject: Error in credit report, {ref}\n\n"
            f"I dispute this entry because {REASON[c['type']]}. {ask}\n\nRegards,\n{name}")

def debts(report):
    out = []
    for a in report["accounts"]:
        if a["status"] == "active" and a["ownership"] != "not_mine" and a["balance"] > 0:
            minimum = a["emi"] or max(500, 0.05 * a["balance"])
            out.append({"id": a["id"], "name": f"{a['lender']} ..{a['last4']}", "balance": a["balance"],
                        "apr": a["apr"], "min": minimum})
    return out

def payoff(ds, extra, strategy):
    """Monthly simulation with a fixed budget, so freed minimums roll over."""
    ds = copy.deepcopy(ds)
    budget = sum(d["min"] for d in ds) + extra
    key = (lambda d: -d["apr"]) if strategy == "avalanche" else (lambda d: d["balance"])
    order = [d["name"] for d in sorted(ds, key=key)]
    months, interest = 0, 0.0
    while any(d["balance"] > 0.5 for d in ds) and months < 600:
        months += 1
        for d in ds:
            i = d["balance"] * d["apr"] / 1200
            d["balance"] += i
            interest += i
        left = budget
        for d in ds:
            p = min(d["min"], d["balance"], left)
            d["balance"] -= p
            left -= p
        for d in sorted(ds, key=key):
            p = min(d["balance"], left)
            d["balance"] -= p
            left -= p
    paid = all(d["balance"] <= 0.5 for d in ds)
    return {"months": months if paid else None, "interest": round(interest), "order": order, "monthly": round(budget)}

def emi_schedule(report, salary_day, today):
    payday = next_day_of_month(today, salary_day)
    rows = []
    for a in report["accounts"]:
        if a["status"] == "active" and a["ownership"] != "not_mine" and a["due_day"]:
            due = next_day_of_month(today, a["due_day"])
            rows.append({"name": f"{a['lender']} ..{a['last4']}", "due": due.isoformat(),
                         "amount": round(a["emi"] or 0.05 * a["balance"]), "before_salary": due < payday})
    return sorted(rows, key=lambda r: r["due"])

def compare_refinance(report, new_apr=16, fee_pct=2):
    """One-year rough estimate at an ASSUMED rate; eligibility is up to the lender."""
    rows = []
    for d in debts(report):
        saving = d["balance"] * ((d["apr"] - new_apr) / 100 - fee_pct / 100)
        if saving > 0:
            rows.append({"name": d["name"], "apr": d["apr"], "new_apr": new_apr, "saving": round(saving),
                         "caveat": "Estimate only. Approval needs a lender check and adds an enquiry."})
    return rows

def what_if(report, profile, claims, payments, today):
    after = copy.deepcopy(report)
    for a in after["accounts"]:
        paid = max(0, payments.get(a["id"], 0))
        if paid >= a["overdue"]:
            a["dpd"] = 0
        a["overdue"] = max(0, a["overdue"] - paid)
        a["balance"] = max(0, a["balance"] - paid)
    view = lambda r: {"metrics": diagnosis.metrics(r, profile, today),
                      "problems": diagnosis.diagnose(r, profile, claims, today)}
    return {"before": view(report), "after": view(after)}
