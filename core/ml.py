"""ML layer. Rules remain the default. A model is used only after training on REAL outcomes (MIN_REAL rows).
Models trained on synthetic data exist only to test the pipeline and are never served to users.
Nothing here calculates or predicts an official bureau score."""
import json, math, hashlib, datetime as dt
from . import db

FEATURES = ["utilisation", "max_dpd", "enquiries_6m", "age_months", "dsr", "n_accounts", "income"]
MIN_REAL = 500
_state = {"model": None, "version": "rules-v1", "meta": {}}

def features(m, income=0):
    return {"utilisation": m["utilisation"], "max_dpd": m["max_dpd"], "enquiries_6m": m["enquiries_6m"],
            "age_months": m["age_months"], "dsr": m["dsr"], "n_accounts": m["accounts"], "income": income}

def _vec(f):
    return [float(f.get(k, 0) or 0) for k in FEATURES]

def log_outcome(uid, case, outcome, cycles=0):
    """Called when verification reaches a decision. This is the future training set."""
    db.insert("case_outcomes", uid=uid, case_id=case["id"], type=case["type"], features=json.dumps(case.get("features", {})),
              action_option=case.get("option", 0), outcome=outcome, cycles=cycles, ts=db.now())

def outcome_rows():
    return [dict(r) for r in db.q("select * from case_outcomes")]

def risk_training_rows():
    """Pairs of consecutive confirmed reports. Features come from report t, label = any account 30+ DPD in report t+1."""
    from . import diagnosis
    rows = []
    for u in db.q("select distinct uid from snapshots where confirmed=1"):
        snaps = [x for x in (db.try_unseal(s["data"]) for s in db.q("select data from snapshots where uid=? and confirmed=1 order by as_of, id", u["uid"])) if x]
        for a, b in zip(snaps, snaps[1:]):
            m = diagnosis.metrics(a, {}, dt.date.fromisoformat(a["as_of"]))
            label = int(any(x["dpd"] >= 30 for x in b["accounts"] if x["ownership"] != "not_mine"))
            rows.append((features(m), label))
    return rows

def synthetic_rows(n=2000, seed=7):
    """Pipeline test data only. The label rule is invented, so any metric on it says nothing about real users."""
    import random
    r = random.Random(seed)
    out = []
    for _ in range(n):
        f = {"utilisation": r.uniform(0, 100), "max_dpd": r.choice([0, 0, 0, 30, 60]), "enquiries_6m": r.randint(0, 8),
             "age_months": r.randint(0, 120), "dsr": r.uniform(5, 70), "n_accounts": r.randint(0, 8), "income": r.uniform(15000, 150000)}
        z = -3 + 0.025 * f["utilisation"] + 0.03 * f["max_dpd"] + 0.15 * f["enquiries_6m"] + 0.03 * f["dsr"]
        out.append((f, int(r.random() < 1 / (1 + math.exp(-z)))))
    return out

def train(rows, synthetic=False):
    """Fit a logistic regression, report AUC and Brier on a held-out split. Refuses real training below MIN_REAL rows."""
    if not synthetic and len(rows) < MIN_REAL:
        return {"trained": False, "reason": f"need {MIN_REAL} real rows, have {len(rows)}", "version": version()}
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import roc_auc_score, brier_score_loss
    X, y = [_vec(f) for f, _ in rows], [l for _, l in rows]
    if len(set(y)) < 2:
        return {"trained": False, "reason": "only one class in labels", "version": version()}
    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.25, random_state=1, stratify=y)
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=500, class_weight="balanced"))
    model.fit(Xtr, ytr)
    p = model.predict_proba(Xte)[:, 1]
    tag = hashlib.sha1(json.dumps(X[:50]).encode()).hexdigest()[:6]
    meta = {"auc": round(roc_auc_score(yte, p), 3), "brier": round(brier_score_loss(yte, p), 3), "n": len(rows),
            "synthetic": synthetic, "means": [sum(c) / len(c) for c in zip(*X)],
            "stds": [max(1e-9, (sum((v - sum(c) / len(c)) ** 2 for v in c) / len(c)) ** 0.5) for c in zip(*X)]}
    _state.update(model=model, meta=meta, version=f"{'synthetic' if synthetic else 'lr'}-{tag}")
    return {"trained": True, "version": _state["version"], **{k: meta[k] for k in ("auc", "brier", "n", "synthetic")}}

def _usable():
    return _state["model"] is not None and not _state["meta"].get("synthetic")

def risk_probability(f):
    """Chance of a 30+ DPD mark by the next report. None unless a real-data model is loaded."""
    return round(float(_state["model"].predict_proba([_vec(f)])[0][1]), 3) if _usable() else None

def relapse_probability(f):
    return None

def dispute_success(f):
    """Observed share of confirmed dispute outcomes once there is enough history; otherwise unknown."""
    rows = [r for r in outcome_rows() if r["type"] in ("NOT_MINE", "DUPLICATE", "WRONGLY_ACTIVE")]
    return round(sum(r["outcome"] == "confirmed" for r in rows) / len(rows), 2) if len(rows) >= 30 else None

def time_to_improve(f, kind):
    """Median cycles to a confirmed outcome for this case type once 30+ examples exist; otherwise the rule default."""
    c = sorted(r["cycles"] for r in outcome_rows() if r["type"] == kind and r["outcome"] == "confirmed")
    return c[len(c) // 2] if len(c) >= 30 else (6 if kind == "THIN_FILE" else 2)

def action_uplift(kind):
    """Confirmed rate per action option. The ranker may blend this into rank() only when each option has 30+ cases."""
    stats = {}
    for r in outcome_rows():
        if r["type"] == kind:
            s = stats.setdefault(r["action_option"], [0, 0])
            s[0] += r["outcome"] == "confirmed"
            s[1] += 1
    return {k: round(a / n, 2) for k, (a, n) in stats.items() if n >= 30}

def psi(expected, actual, bins=10):
    lo, hi = min(expected), max(expected)
    if hi == lo:
        return 0.0
    edge = lambda v: min(bins - 1, max(0, int((v - lo) / (hi - lo) * bins)))
    e, a = [1e-4] * bins, [1e-4] * bins
    for v in expected: e[edge(v)] += 1
    for v in actual: a[edge(v)] += 1
    se, sa = sum(e), sum(a)
    return round(sum((x / sa - y / se) * math.log((x / sa) / (y / se)) for x, y in zip(a, e)), 3)

def monitoring(recent_features=None, reference=None):
    """Drift via PSI per feature (above 0.25 means retrain) plus training metrics."""
    out = dict(_state["meta"]) if _state["model"] else {}
    out.pop("means", None); out.pop("stds", None)
    if recent_features and reference:
        out["psi"] = {k: psi([f[k] for f in reference], [f[k] for f in recent_features]) for k in FEATURES}
        out["retrain_needed"] = any(v > 0.25 for v in out["psi"].values())
    return out

def version():
    return _state["version"]

def retrain():
    rows = risk_training_rows()
    res = train(rows)
    return res["version"] if res["trained"] else version()
