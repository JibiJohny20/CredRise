import io, json, os, re, secrets, datetime as dt
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort, g, send_file, Response
from werkzeug.security import generate_password_hash, check_password_hash
from core import db, parser, diagnosis, actions, cases, verify, jobs, ml, adapters, security, progress

DEMO = os.environ.get("CP_DEMO", "0") == "1"
PURPOSE = "Analyse my credit information, create improvement plans, send reminders and verify changes"

def J(row, key):
    return json.loads(row[key] or "{}")

def create_app():
    app = Flask(__name__)
    db.init()
    db.repair_snapshots()
    keyfile = db.DATA / "session.key"
    if os.environ.get("CP_SECRET_KEY"):
        app.secret_key = os.environ["CP_SECRET_KEY"]
    else:
        if not keyfile.exists():
            keyfile.write_text(secrets.token_hex(32))
        app.secret_key = keyfile.read_text()
    security.configure(app)
    app.config.update(MAX_CONTENT_LENGTH=6 * 1024 * 1024, SESSION_COOKIE_SAMESITE="Lax")
    if not db.one("select 1 from users where role='admin'"):
        admin_pw = os.environ.get("CP_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        if not os.environ.get("CP_ADMIN_PASSWORD"):
            print("Generated admin password:", admin_pw)
        db.insert("users", name="Admin", email="admin@creditpath.local", role="admin", verified=1,
                  pw=generate_password_hash(admin_pw), created=db.now())
    if not db.get_meta("sample_anchor"):
        db.set_meta("sample_anchor", db.today().isoformat())

    @app.before_request
    def load_user():
        g.user = db.one("select * from users where id=?", session.get("uid", 0))
        if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
            abort(400, "Form expired. Go back and reload.")

    @app.context_processor
    def inject():
        session.setdefault("csrf", secrets.token_hex(16))
        unread = db.one("select count(*) n from notifications where uid=? and channel='in_app' and read=0",
                        g.user["id"])["n"] if g.get("user") else 0
        return {"user": g.get("user"), "csrf": session["csrf"], "today": db.today(), "unread": unread, "demo": DEMO}

    routes(app)
    return app

def login_required(f):
    @wraps(f)
    def inner(*a, **k):
        if not g.user or not g.user["verified"]:
            return redirect(url_for("login"))
        return f(*a, **k)
    return inner

def admin_required(f):
    @wraps(f)
    def inner(*a, **k):
        if not g.user or g.user["role"] != "admin":
            abort(403)
        return f(*a, **k)
    return inner

def consented(uid):
    return db.one("select 1 from consents where uid=? and withdrawn_at is null", uid)

def profile_of(u):
    return {**J(u, "profile"), "goal": u["goal"]}

def latest(uid, baseline=False):
    r = db.one(f"select * from snapshots where uid=? and confirmed=1 {'and baseline=1' if baseline else ''} order by id desc", uid)
    if not r:
        return None, None
    data = db.try_unseal(r["data"])
    if data is None:
        db.q("update snapshots set confirmed=0 where id=?", r["id"])
        return latest(uid, baseline)
    return r, data

def sync(uid):
    """Diagnose the latest confirmed report; open, refresh or close cases."""
    u = db.one("select * from users where id=?", uid)
    snap, report = latest(uid)
    if not report:
        return
    profile, claims, today = profile_of(u), J(u, "claims"), db.today()
    m = diagnosis.metrics(report, profile, today)
    probs = diagnosis.diagnose(report, profile, claims, today)
    feats = ml.features(m, profile.get("income", 0))
    accounts = {a["id"]: a for a in report["accounts"]}
    found = {(p["type"], p["account_id"]) for p in probs}
    for c in cases.for_user(uid, True):
        if c["state"] == "AWAITING_USER" and (c["type"], c["account_id"]) not in found:
            cases.move(c, "CLOSED", "system", "problem no longer present", close_reason="resolved_without_action")
    for p in probs:
        relapse = p["type"] == "MISSED_PAYMENT" and not snap["baseline"]
        cid = cases.create(uid, p, accounts.get(p["account_id"], {}), snap["id"], feats, profile, relapse)
        c = cases.load(cid)
        if c["state"] == "AWAITING_USER":
            c.update({k: v for k, v in p.items() if k not in ("type", "account_id")})
            c.update(features=feats, baseline_account=accounts.get(p["account_id"], {}))
            cases.plan(c, c["baseline_account"], profile, c.get("option", 0))
            cases.save(c)
            if relapse and c["snapshot_id"] == snap["id"]:
                db.notify(uid, f"Recovery plan: {c['action']['text']}. One late payment is fixable.")

def confirm_report(uid, sid, report):
    baseline = 0 if db.one("select 1 from snapshots where uid=? and baseline=1 and id!=?", uid, sid) else 1
    db.q("update snapshots set data=?, as_of=?, confirmed=1, baseline=? where id=?",
         db.seal(report), report["as_of"], baseline, sid)
    db.audit(uid, "report confirmed", f"snapshot {sid}")
    u = db.one("select * from users where id=?", uid)
    results = verify.apply(uid, report, profile_of(u))
    sync(uid)
    jobs.on_report(uid, report, diagnosis.metrics(report, profile_of(u), db.today()))
    jobs.run_due()
    return results

def new_snapshot(uid, report, source, path=""):
    return db.insert("snapshots", uid=uid, as_of=report.get("as_of", ""), source=source,
                     data=db.seal(report), file_path=path, created=db.now())

def empty_report():
    return {"as_of": db.today().isoformat(), "bureau": "CIBIL", "score": None, "personal": {}, "accounts": [], "enquiries": []}

def sample_pdf(stage):
    from reportlab.pdfgen import canvas
    anchor = dt.date.fromisoformat(db.get_meta("sample_anchor"))
    r = adapters.sample_report(db.today(), stage, anchor)
    names = {v: k.title() for k, v in parser.LABELS.items() if k not in ("member name", "credit limit")}
    names.update(limit="Credit Limit", last4="Account Number", apr="Interest Rate", emi="EMI")
    lines = ["CreditPath SYNTHETIC sample report (not a bureau document)", f"Report Date: {r['as_of']}",
             f"Bureau: {r['bureau']}", f"Score: {r['score']}", "Name: Demo User"]
    for i, a in enumerate(r["accounts"], 1):
        lines += ["", f"Account {i}"] + [f"{names[k]}: {a[k]}" for k in parser.FIELDS]
        lines.append("Payment History: " + " ".join(map(str, a["history"])))
    lines += [""] + [f"Enquiry: {e['date']} {e['lender']}" for e in r["enquiries"]]
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf)
    y = 800
    for line in lines:
        if y < 50:
            pdf.showPage()
            y = 800
        pdf.drawString(50, y, line)
        y -= 16
    pdf.save()
    return buf.getvalue()

def streak(report):
    """Consecutive most-recent months with no days past due on any account."""
    hist = [a["history"] for a in report["accounts"] if a.get("history") and a["ownership"] != "not_mine"]
    n = 0
    for month in zip(*hist):
        if any(month):
            break
        n += 1
    return n, [f"{x}-month on-time badge" for x in (3, 6, 12) if n >= x]

def progress_rows(uid):
    _, base = latest(uid, True)
    _, last = latest(uid)
    if not base:
        return []
    rows = []
    for a in base["accounts"]:
        b, _ = verify.match(a, last["accounts"])
        rows.append({"name": f"{a['lender']} ..{a['last4']}", "a": a, "b": b})
    return rows

def program_metrics():
    out = {"dpd_reduction": 0, "cured": 0, "util_change": [], "relapsed": 0, "users": 0, "score_90": [], "score_180": []}
    for u in db.q("select * from users where role='user'"):
        rows = progress_rows(u["id"])
        if not rows:
            continue
        out["users"] += 1
        for r in rows:
            a, b = r["a"], r["b"]
            if not b:
                continue
            out["dpd_reduction"] += a["dpd"] - b["dpd"]
            out["cured"] += int(a["dpd"] > 0 and b["dpd"] == 0)
            if a["type"] in parser.CARDS and a["limit"] and b["limit"]:
                out["util_change"].append(100 * (b["balance"] / b["limit"] - a["balance"] / a["limit"]))
        cs = cases.for_user(u["id"])
        out["relapsed"] += int(any(c.get("relapse") for c in cs))
        snaps = [x for x in (db.try_unseal(s["data"]) for s in db.q("select data from snapshots where uid=? and confirmed=1 order by id", u["id"])) if x]
        base = snaps[0]
        for days, key in ((90, "score_90"), (180, "score_180")):
            later = [s for s in snaps if s["score"] and s["as_of"] and base["as_of"] and
                     (dt.date.fromisoformat(s["as_of"]) - dt.date.fromisoformat(base["as_of"])).days >= days]
            if later and base["score"]:
                out[key].append(later[0]["score"] - base["score"])
    allc = [cases.load(r["id"]) for r in db.q("select id from cases")]
    acted = [c for c in allc if c.get("action_date") or c.get("verified_on")]
    disputes = [c for c in allc if c["type"] in actions.DISPUTES and c.get("action_date")]
    solved = [c for c in disputes if c.get("verified_on")]
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else "not enough data"
    return {
        "Users with a baseline": out["users"],
        "Total days-past-due reduction": out["dpd_reduction"],
        "Accounts cured to current": out["cured"],
        "Average card utilisation change (points)": avg(out["util_change"]),
        "Dispute resolution rate": f"{len(solved)}/{len(disputes)}",
        "Average dispute resolution (days)": avg([(dt.date.fromisoformat(c["verified_on"]) - dt.date.fromisoformat(c["action_date"])).days for c in solved if c.get("action_date")]),
        "Actions verified in a later report": f"{sum(bool(c.get('verified_on')) for c in acted)}/{len(acted)}",
        "Score change at 90 days": avg(out["score_90"]),
        "Score change at 180 days": avg(out["score_180"]),
        "Users who relapsed": out["relapsed"],
    }

def routes(app):
    @app.route("/")
    def home():
        return redirect(url_for("dashboard")) if g.user else render_template("home.html")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            f = request.form
            email, phone, pan = f["email"].strip().lower(), re.sub(r"\D", "", f["phone"]), f.get("pan", "").strip().upper()
            error = None
            if not f.get("consent"):
                error = "Consent is required to continue."
            elif not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email) or len(phone) < 10:
                error = "Enter a valid email and 10-digit phone number."
            elif len(f["password"]) < 8:
                error = "Password needs at least 8 characters."
            elif pan and not re.match(r"^[A-Z]{5}\d{4}[A-Z]$", pan):
                error = "PAN format looks wrong."
            elif db.one("select 1 from users where email=?", email):
                error = "That email is already registered."
            if error:
                flash(error)
                return render_template("register.html", purpose=PURPOSE)
            uid = db.insert("users", name=f["name"].strip(), email=email, phone=phone, pan=db.encrypt(pan),
                            pw=generate_password_hash(f["password"]), created=db.now(),
                            otp_email=f"{secrets.randbelow(10**6):06d}", otp_phone=f"{secrets.randbelow(10**6):06d}")
            db.insert("consents", uid=uid, purpose=PURPOSE, retention_days=int(f.get("retention", 180)), given_at=db.now())
            db.audit(uid, "consent given", PURPOSE)
            security.otp_issue(uid)
            session.clear()
            session["pending"] = uid
            return redirect(url_for("otp"))
        return render_template("register.html", purpose=PURPOSE)

    @app.route("/verify", methods=["GET", "POST"])
    def otp():
        u = db.one("select * from users where id=?", session.get("pending", 0))
        if not u:
            return redirect(url_for("login"))
        if request.method == "POST":
            key = f"otp:{u['id']}:{db.today()}"
            tries = int(db.get_meta(key, 0)) + 1
            db.set_meta(key, tries)
            if not security.otp_fresh(u["id"]):
                flash("Codes expired. Log in again to get new ones.")
                return redirect(url_for("login"))
            if tries <= 5 and request.form["email_code"] == u["otp_email"] and request.form["phone_code"] == u["otp_phone"]:
                db.q("update users set verified=1, otp_email=null, otp_phone=null where id=?", u["id"])
                session.clear()
                session["uid"] = u["id"]
                return redirect(url_for("onboard"))
            flash("Codes do not match." if tries <= 5 else "Too many attempts. Try again tomorrow.")
        sent = [adapters.send_otp("email", u["email"], u["otp_email"]), adapters.send_otp("sms", u["phone"], u["otp_phone"])]
        return render_template("otp.html", sent=sent)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form["email"].strip().lower()
            if not security.throttle(f"login:{email}", 5) or not security.throttle(f"loginip:{request.remote_addr}", 30):
                flash("Too many attempts. Try again in 15 minutes.")
                return render_template("login.html"), 429
            u = db.one("select * from users where email=?", email)
            if u and check_password_hash(u["pw"], request.form["password"]):
                session.clear()
                if not u["verified"]:
                    security.otp_issue(u["id"])
                    db.q("update users set otp_email=?, otp_phone=? where id=?",
                         f"{secrets.randbelow(10**6):06d}", f"{secrets.randbelow(10**6):06d}", u["id"])
                    session["pending"] = u["id"]
                    return redirect(url_for("otp"))
                session["uid"] = u["id"]
                security.clear(f"login:{email}")
                db.audit(u["id"], "login")
                return redirect(url_for("admin" if u["role"] == "admin" else "dashboard"))
            flash("Wrong email or password.")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("home"))

    @app.route("/demo", methods=["POST"])
    def demo():
        if not DEMO:
            abort(404)
        uid = db.insert("users", name="Demo User", email=f"demo{secrets.token_hex(4)}@creditpath.local", phone="9000000000",
                        pw=generate_password_hash(secrets.token_hex(8)), verified=1, goal="approval", created=db.now(),
                        profile=json.dumps({"income": 60000, "expenses": 28000, "dependants": 1, "salary_day": 1, "employment": "salaried"}))
        db.insert("consents", uid=uid, purpose=PURPOSE, retention_days=180, given_at=db.now())
        session.clear()
        session["uid"] = uid
        raw = sample_pdf("baseline")
        report = parser.parse_pdf(raw)
        confirm_report(uid, new_snapshot(uid, report, "pdf", db.save_file(raw)), report)
        return redirect(url_for("dashboard"))

    @app.route("/onboard", methods=["GET", "POST"])
    @login_required
    def onboard():
        uid = g.user["id"]
        if request.method == "POST":
            if not consented(uid):
                flash("You withdrew consent. Give it again under Privacy.")
                return redirect(url_for("privacy"))
            path = request.form["path"]
            if path == "skip":
                return redirect(url_for("dashboard"))
            if path == "manual":
                _, last = latest(uid)
                report = last or empty_report()
                report["as_of"] = db.today().isoformat()
                return redirect(url_for("confirm", sid=new_snapshot(uid, report, "manual")))
            if path == "connect":
                anchor = dt.date.fromisoformat(db.get_meta("sample_anchor"))
                report = adapters.sample_report(db.today(), "baseline", anchor)
                db.audit(uid, "simulated bureau connection")
                return redirect(url_for("confirm", sid=new_snapshot(uid, report, "connected")))
            f = request.files.get("report")
            raw = f.read() if f else b""
            try:
                report = parser.parse_pdf(raw)
            except parser.ParseError as e:
                stored = db.save_file(raw) if raw else ""
                db.admin_task(uid, "failed parse", f"{e} [{os.path.basename(stored)}]")
                flash(f"{e}. An admin review task was created. You can enter details manually.")
                return redirect(url_for("onboard"))
            db.audit(uid, "report uploaded", "OCR used" if report["ocr"] else "text PDF")
            return redirect(url_for("confirm", sid=new_snapshot(uid, report, "pdf", db.save_file(raw))))
        return render_template("onboard.html")

    @app.route("/sample/<stage>.pdf")
    def sample(stage):
        if stage not in ("baseline", "improved", "worse"):
            abort(404)
        return send_file(io.BytesIO(sample_pdf(stage)), mimetype="application/pdf", as_attachment=True,
                         download_name=f"sample-{stage}.pdf")

    @app.route("/confirm/<int:sid>", methods=["GET", "POST"])
    @login_required
    def confirm(sid):
        uid = g.user["id"]
        snap = db.one("select * from snapshots where id=? and uid=? and confirmed=0", sid, uid) or abort(404)
        report = db.unseal(snap["data"])
        if not consented(uid):
            flash("You withdrew consent. Give it again under Privacy.")
            return redirect(url_for("privacy"))
        if request.method == "POST":
            f, accounts, claims = request.form, [], {}
            for i in range(int(f["rows"])):
                if not f.get(f"{i}-lender", "").strip():
                    continue
                raw = {k: f.get(f"{i}-{k}", "") for k in parser.FIELDS + ["history", "id"]}
                a = parser.normalise(raw, i)
                a["date_reported"] = a["date_reported"] or parser.iso(f["as_of"])
                accounts.append(a)
                claims[a["id"]] = f.get(f"{i}-claim", "")
            enquiries = []
            for line in f.get("enquiries", "").splitlines():
                date, _, lender = line.strip().partition(" ")
                if parser.iso(date):
                    enquiries.append({"date": parser.iso(date), "lender": lender.strip()})
            as_of = parser.iso(f["as_of"])
            prior, _ = latest(uid)
            if not as_of or as_of > db.today().isoformat() or (prior and as_of < prior["as_of"]):
                flash("Report date must be valid, not in the future and not older than your last report.")
                return redirect(url_for("confirm", sid=sid))
            report.update(accounts=accounts, enquiries=enquiries, as_of=as_of, bureau=f["bureau"],
                          score=int(parser.number(f.get("score"))) or None)
            db.q("update users set claims=? where id=?", json.dumps({**J(g.user, "claims"), **claims}), uid)
            results = confirm_report(uid, sid, report)
            for r in results:
                flash(f"{r['title']}: {r['outcome'].upper()} ({r['detail']})")
            return redirect(url_for("dashboard"))
        rows = report["accounts"] + [{} for _ in range(3 if not report["accounts"] else 1)]
        return render_template("confirm.html", r=report, rows=rows, claims=J(g.user, "claims"), P=parser)

    @app.route("/dashboard")
    @login_required
    def dashboard():
        uid = g.user["id"]
        jobs.run_due()
        _, report = latest(uid)
        if not report:
            return render_template("dashboard.html", report=None)
        profile = profile_of(g.user)
        m = diagnosis.metrics(report, profile, db.today())
        probs = diagnosis.diagnose(report, profile, J(g.user, "claims"), db.today())
        open_cases = cases.for_user(uid, True)
        scores = [(s["as_of"], d["score"]) for s in
                  db.q("select * from snapshots where uid=? and confirmed=1 order by id", uid)
                  if (d := db.try_unseal(s["data"]))]
        feats = ml.features(m, profile.get("income", 0))
        return render_template("dashboard.html", report=report, m=m, probs=probs, band=diagnosis.risk_band(probs),
                               cases=open_cases, all_cases=cases.for_user(uid), scores=[s for s in scores if s[1]],
                               streak=streak(report), progress=progress_rows(uid), risk=ml.risk_probability(feats),
                               relapse=ml.relapse_probability(feats))

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        uid = g.user["id"]
        if request.method == "POST":
            f = request.form
            data = {k: parser.number(f.get(k)) for k in ("income", "expenses", "existing_emis", "dependants")}
            data["salary_day"] = min(31, max(1, int(parser.number(f.get("salary_day")) or 1)))
            data["employment"] = f.get("employment", "")
            prefs = {"channels": f.getlist("channels")}
            db.q("update users set profile=?, prefs=?, goal=? where id=?", json.dumps(data), json.dumps(prefs), f.get("goal"), uid)
            db.audit(uid, "profile updated")
            sync(uid)
            flash("Saved. Diagnosis and ranking updated.")
            return redirect(url_for("dashboard"))
        return render_template("profile.html", p=J(g.user, "profile"), prefs=J(g.user, "prefs"))

    @app.route("/case/<int:cid>", methods=["GET", "POST"])
    @login_required
    def case(cid):
        uid = g.user["id"]
        c = cases.load(cid, uid) or abort(404)
        account = c.get("baseline_account") or {}
        if request.method == "POST":
            try:
                case_action(c, account, request.form.get("do"))
            except cases.TransitionError as e:
                flash(str(e))
            return redirect(url_for("case", cid=cid))
        letters = {k: adapters.llm_rewrite(actions.dispute_letter(c, g.user["name"], account, db.today(), k))
                   for k in ("lender", "bureau", "ombudsman")} if c["type"] in actions.DISPUTES else {}
        return render_template("case.html", c=c, log=cases.history(cid), letters=letters,
                               checklist=actions.CHECKLIST.get(c["type"]), stages=verify.STAGES,
                               proofs=db.q("select * from proofs where case_id=?", cid))

    def case_action(c, account, do):
        uid, f = c["uid"], request.form
        if do == "accept":
            if not f.get("commit"):
                flash("Tick the commitment box first.")
                return
            cases.move(c, "SCHEDULED", "user", "commitment: " + c["action"]["text"])
            jobs.on_commit(c)
        elif do == "snooze":
            c["snoozed_until"] = (db.today() + dt.timedelta(days=7)).isoformat()
            jobs.schedule(uid, "snooze", db.today() + dt.timedelta(days=7), "Ready to take this on now?", c["id"])
            flash("Snoozed for 7 days.")
        elif do == "alternative":
            if c["state"] != "AWAITING_USER":
                raise cases.TransitionError("Alternatives are offered before you commit")
            cases.move(c, "PLAN_READY", "user", "asked for an alternative")
            cases.plan(c, account, profile_of(g.user), c.get("option", 0) + 1)
            cases.move(c, "AWAITING_USER", "system")
        elif do == "decline":
            cases.move(c, "CLOSED", "user", f.get("reason", "declined"), close_reason="declined")
            jobs.drop(uid, ["action", "missed", "snooze"], c["id"])
        elif do == "start":
            cases.move(c, "IN_PROGRESS", "user")
            if c["action"]["cost"] and c["type"] == "MISSED_PAYMENT":
                m = adapters.create_mandate(c["account_id"], account.get("emi", 0), account.get("due_day", 0))
                flash(f"Autopay setup (simulated): {m['mandate_id']}. Set a real mandate in your bank app.")
        elif do == "proof":
            up = request.files.get("proof")
            raw = up.read() if up else b""
            if not raw.startswith((b"%PDF", b"\x89PNG", b"\xff\xd8")):
                flash("Upload a PDF, PNG or JPG receipt.")
                return
            db.insert("proofs", case_id=c["id"], name=os.path.basename(up.filename)[:80], path=db.save_file(raw), ts=db.now())
            db.audit(uid, "proof uploaded", f"case {c['id']}")
        elif do == "done":
            cases.move(c, "AWAITING_BUREAU", "user", f.get("note", "marked complete"))
            c["action_date"] = db.today().isoformat()
            c["next_review_at"] = (db.today() + dt.timedelta(days=14)).isoformat()
            jobs.on_completed(c)
        elif do == "resubmit":
            cases.move(c, "AWAITING_BUREAU", "user", "proof or ticket: " + f.get("note", ""))
        elif do == "ack":
            c["dispute_ack"] = f.get("note", "")[:80]
            c["dispute_date"] = db.today().isoformat()
            jobs.schedule(uid, "dispute30", db.today() + dt.timedelta(days=30), "30 days have passed. Claim compensation and escalate if unresolved.", c["id"])
        elif do == "match":
            c["confirmed_match"] = c.pop("pending_match", None)
            cases.save(c)
            _, report = latest(uid)
            verify.apply(uid, report, profile_of(g.user))
            return
        cases.save(c)

    @app.route("/proof/<int:pid>")
    @login_required
    def proof(pid):
        p = db.one("select p.* from proofs p join cases c on c.id=p.case_id where p.id=? and c.uid=?", pid, g.user["id"]) or abort(404)
        return send_file(io.BytesIO(db.read_file(p["path"])), as_attachment=True, download_name=p["name"])

    @app.route("/progress")
    @login_required
    def progress_view():
        pts = progress.series(g.user["id"], profile_of(g.user))
        _, report = latest(g.user["id"])
        st = progress.streaks(report) if report else None
        clocks = {c["id"]: progress.dispute_clock(c, db.today()) for c in cases.for_user(g.user["id"], True) if c.get("dispute_date")}
        return render_template("progress.html", pts=pts, delta=progress.delta(pts), st=st,
                               ms=progress.milestone(st["worst"]) if st else None, clocks=clocks)

    @app.route("/planner")
    @login_required
    def planner():
        _, report = latest(g.user["id"])
        if not report:
            return redirect(url_for("onboard"))
        profile = profile_of(g.user)
        a = request.args
        extra = parser.number(a.get("extra", "3000"))
        ds = actions.debts(report)
        payments = {x["id"]: parser.number(a.get("pay_" + x["id"])) for x in report["accounts"]}
        return render_template("planner.html", extra=extra, payments=payments, accounts=report["accounts"],
            avalanche=actions.payoff(ds, extra, "avalanche"), snowball=actions.payoff(ds, extra, "snowball"),
            schedule=actions.emi_schedule(report, profile.get("salary_day", 1), db.today()),
            refi=actions.compare_refinance(report),
            whatif=actions.what_if(report, profile, J(g.user, "claims"), payments, db.today()))

    @app.route("/notifications")
    @login_required
    def notifications():
        rows = db.q("select * from notifications where uid=? order by id desc limit 100", g.user["id"])
        db.q("update notifications set read=1 where uid=?", g.user["id"])
        return render_template("notifications.html", rows=rows)

    @app.route("/privacy", methods=["GET", "POST"])
    @login_required
    def privacy():
        uid = g.user["id"]
        if request.method == "POST":
            do = request.form["do"]
            if do == "withdraw":
                db.q("update consents set withdrawn_at=? where uid=? and withdrawn_at is null", db.now(), uid)
                jobs.erase_files(uid)
                db.q("update events set done=1 where uid=?", uid)
                db.audit(uid, "consent withdrawn", "raw files erased, reminders stopped")
            elif do == "consent" and not consented(uid):
                db.insert("consents", uid=uid, purpose=PURPOSE, retention_days=180, given_at=db.now())
                db.audit(uid, "consent given", PURPOSE)
            elif do == "delete":
                jobs.erase_files(uid)
                for p in db.q("select p.path from proofs p join cases c on c.id=p.case_id where c.uid=?", uid):
                    if os.path.exists(p["path"]):
                        os.remove(p["path"])
                for sql in ("delete from proofs where case_id in (select id from cases where uid=?)",
                            "delete from case_log where case_id in (select id from cases where uid=?)"):
                    db.q(sql, uid)
                for t in ("case_outcomes", "snapshots", "cases", "events", "notifications", "support", "tasks"):
                    db.q(f"delete from {t} where uid=?", uid)
                db.q("delete from users where id=?", uid)
                db.audit(uid, "account deleted")
                session.clear()
                return redirect(url_for("home"))
            return redirect(url_for("privacy"))
        return render_template("privacy.html", consents=db.q("select * from consents where uid=? order by id", uid),
                               log=db.q("select * from audit where uid=? order by id desc limit 50", uid))

    @app.route("/support", methods=["GET", "POST"])
    @login_required
    def support():
        if request.method == "POST" and request.form["msg"].strip():
            db.insert("support", uid=g.user["id"], msg=request.form["msg"][:1000], ts=db.now())
            return redirect(url_for("support"))
        return render_template("support.html", rows=db.q("select * from support where uid=? order by id desc", g.user["id"]))

    @app.route("/demo-tools", methods=["POST"])
    @login_required
    def demo_tools():
        if not DEMO:
            abort(404)
        uid, do = g.user["id"], request.form["do"]
        if do == "act":
            for c in cases.for_user(uid, True):
                if c["state"] == "AWAITING_USER":
                    cases.move(c, "SCHEDULED", "user", "demo commitment")
                    jobs.on_commit(c)
                if c["state"] == "SCHEDULED":
                    cases.move(c, "IN_PROGRESS", "user")
                if c["state"] == "IN_PROGRESS":
                    db.insert("proofs", case_id=c["id"], name="demo-receipt.pdf", path=db.save_file(b"%PDF demo"), ts=db.now())
                    cases.move(c, "AWAITING_BUREAU", "user", "demo completion")
                    c["action_date"] = db.today().isoformat()
                    jobs.on_completed(c)
                    cases.save(c)
            flash("All actions completed with sample proof. Now fast-forward, then load a new report.")
        elif do == "forward":
            db.set_meta("clock_offset", int(db.get_meta("clock_offset", 0)) + 35)
            flash(f"Simulated date is now {db.today()}. {jobs.run_due()} scheduled events ran.")
        elif do in ("improved", "worse", "baseline"):
            raw = sample_pdf(do)
            report = parser.parse_pdf(raw)
            for r in confirm_report(uid, new_snapshot(uid, report, "pdf", db.save_file(raw)), report):
                flash(f"{r['title']}: {r['outcome'].upper()} ({r['detail']})")
        return redirect(url_for("dashboard"))

    @app.route("/admin", methods=["GET", "POST"])
    @admin_required
    def admin():
        if request.method == "POST":
            f = request.form
            if f["do"] == "task":
                db.q("update tasks set status='resolved' where id=?", f["id"])
            elif f["do"] == "reply":
                db.q("update support set reply=? where id=?", f["reply"][:1000], f["id"])
            elif f["do"] == "retrain":
                flash(f"Retrained as {ml.retrain()}")
            elif f["do"] == "run":
                flash(f"{jobs.run_due()} events processed")
            db.audit(g.user["id"], "admin " + f["do"], f.get("id", ""), "admin")
            return redirect(url_for("admin"))
        allc = [cases.load(r["id"]) for r in db.q("select id from cases order by id desc limit 100")]
        lenders = {}
        for c in allc:
            if c.get("lender"):
                row = lenders.setdefault(c["lender"], {"open": 0, "verified": 0})
                row["open" if c["state"] != "CLOSED" else "verified"] += int(c["state"] != "CLOSED" or c["close_reason"] == "achieved")
        return render_template("admin.html", tasks=db.q("select * from tasks where status='open' order by id desc"),
                               tickets=db.q("select * from support order by id desc limit 50"), cases=allc, lenders=lenders,
                               metrics=program_metrics(), mon=ml.monitoring(),
                               log=db.q("select * from audit order by id desc limit 40"))

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)