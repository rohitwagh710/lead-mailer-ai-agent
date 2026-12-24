"""Lead Mailer - web app.  Run locally:  python app.py   Production:  gunicorn -w 1 --threads 8 app:app"""
import csv
import io
import json
import os
import re
import time
from collections import defaultdict, deque
from datetime import timedelta
from urllib.parse import urlparse

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, session,
                   url_for)
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import event, func, or_
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import engine
from models import (DEFAULT_FIRST, DEFAULT_FOLLOW1, DEFAULT_FOLLOW2, DEFAULT_LINE_PATTERN, DEFAULT_SUBJECT,
                    STATUS_LABELS, Job, Lead, SendEvent, Suppression, User, db, utcnow)
from security import (decrypt, encrypt, mail_configured, make_token, password_problem, read_token,
                      send_platform_mail)
from icons import icon
from worker import queue_job, start_in_thread, user_busy

HERE = os.path.dirname(os.path.abspath(__file__))
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-zA-Z]{2,}$")
csrf = CSRFProtect()
login_manager = LoginManager()


# =================================================================== app factory
def create_app(start_worker=None):
    app = Flask(__name__)
    dev = os.environ.get("DEV_MODE", "").lower() in ("1", "true", "yes")
    secret = os.environ.get("SECRET_KEY")
    enc = os.environ.get("ENCRYPTION_KEY")
    if not dev and (not secret or not enc):
        raise RuntimeError("Set SECRET_KEY and ENCRYPTION_KEY (long random strings) before running in production.")
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    db_url = os.environ.get("DATABASE_URL", "sqlite:///" + os.path.join(HERE, "data", "app.db"))
    for old in ("postgres://", "postgresql://"):
        if db_url.startswith(old):
            db_url = "postgresql+psycopg://" + db_url[len(old):]
    app.config.update(
        APP_NAME=os.environ.get("APP_NAME", "Lead Mailer"),
        SECRET_KEY=secret or "dev-only-secret-key-change-me",
        ENCRYPTION_KEY=enc or "dev-only-encryption-key-change-me",
        SQLALCHEMY_DATABASE_URI=db_url,
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        DEV_MODE=dev,
        MAX_DAILY_LIMIT=int(os.environ.get("MAX_DAILY_LIMIT", "50")),
        MAIL_SERVER=os.environ.get("MAIL_SERVER", ""),
        MAIL_PORT=os.environ.get("MAIL_PORT", "465"),
        MAIL_USERNAME=os.environ.get("MAIL_USERNAME", ""),
        MAIL_PASSWORD=os.environ.get("MAIL_PASSWORD", ""),
        MAIL_FROM=os.environ.get("MAIL_FROM", ""),
        CONTACT_EMAIL=os.environ.get("CONTACT_EMAIL", ""),
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=not dev,
        REMEMBER_COOKIE_SECURE=not dev,
        REMEMBER_COOKIE_HTTPONLY=True,
        REMEMBER_COOKIE_DURATION=timedelta(days=14),
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),
        WTF_CSRF_TIME_LIMIT=None,
    )
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "login"
    login_manager.login_message = "Please log in to continue."
    login_manager.session_protection = "basic"

    with app.app_context():
        if db_url.startswith("sqlite"):
            @event.listens_for(db.engine, "connect")
            def _sqlite_pragmas(con, _):
                cur = con.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA busy_timeout=10000")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        db.create_all()

    register_routes(app)

    if start_worker is None:
        start_worker = os.environ.get("RUN_WORKER", "1") != "0"
    if start_worker:
        start_in_thread(app)
    return app


@login_manager.user_loader
def load_user(token):
    try:
        uid, ver = token.split(":")
        user = db.session.get(User, int(uid))
    except (ValueError, TypeError):
        return None
    return user if user and str(user.session_version) == ver else None


# =================================================================== small helpers
_hits = defaultdict(deque)


def rate_limited(bucket, limit, per_seconds):
    """Simple in-memory limiter per client IP (enough for one server)."""
    key = (bucket, request.remote_addr)
    now = time.time()
    q = _hits[key]
    while q and q[0] < now - per_seconds:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


def safe_next(target):
    if not target:
        return None
    p = urlparse(target)
    return target if not p.netloc and not p.scheme and target.startswith("/") and not target.startswith("//") else None


def clamp(value, lo, hi, default):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def own_lead(lead_id):
    lead = Lead.query.filter_by(id=lead_id, user_id=current_user.id).first()
    if not lead:
        abort(404)
    return lead


def setup_steps(user):
    ready = Lead.query.filter_by(user_id=user.id, status="new").count()
    any_lead = Lead.query.filter_by(user_id=user.id).count()
    sent = SendEvent.query.filter_by(user_id=user.id).count()
    return [
        ("Confirm your email address", user.email_verified, url_for("verify_pending")),
        ("Add your name and company", bool(user.sender_name and user.company_name), url_for("settings", section="profile")),
        ("Connect your Gmail", bool(user.gmail_verified_at), url_for("settings", section="gmail")),
        ("Add a Google AI key (optional, recommended)", bool(user.gemini_key_enc), url_for("settings", section="ai")),
        ("Review your email", user.tpl_first != DEFAULT_FIRST or sent > 0, url_for("settings", section="email")),
        ("Find your first businesses", any_lead > 0, url_for("find")),
        ("Send your first emails", sent > 0, url_for("send") if ready else url_for("find")),
    ]


def template_problem(text):
    names = set(re.findall(r"{([^{}]*)}", text))
    unknown = [n for n in names if n not in engine.PLACEHOLDERS]
    if unknown:
        return "Unknown placeholder: " + ", ".join("{" + n + "}" for n in sorted(unknown))
    try:
        text.format_map(engine.SafeDict())
    except (ValueError, IndexError):
        return "Check the curly brackets { } in your text: each placeholder needs an opening and closing bracket."
    return None


def send_verification(user):
    token = make_token("verify", {"uid": user.id, "email": user.email})
    link = url_for("verify_email", token=token, _external=True)
    sent = send_platform_mail(user.email, "Confirm your email address",
                              f"Welcome to {g.app_name}.\n\nConfirm your email address by opening this link:\n{link}\n\n"
                              "The link works for 48 hours. If you did not create an account, ignore this email.")
    if not sent and current_app_dev():
        session["dev_link"] = link


def current_app_dev():
    from flask import current_app
    return current_app.config["DEV_MODE"]


# =================================================================== routes
def register_routes(app):

    @app.before_request
    def _globals():
        g.app_name = app.config["APP_NAME"]

    @app.context_processor
    def _ctx():
        from flask_wtf.csrf import generate_csrf
        from markupsafe import Markup
        return {"app_name": app.config["APP_NAME"], "STATUS_LABELS": STATUS_LABELS,
                "contact_email": app.config["CONTACT_EMAIL"],
                "icon": icon,
                "csrf": lambda: Markup('<input type="hidden" name="csrf_token" value="%s">' % generate_csrf())}

    @app.after_request
    def _headers(resp):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "font-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if not app.config["DEV_MODE"]:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if current_user.is_authenticated:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(404)
    def _404(_):
        return render_template("message.html", title="Page not found",
                               text="This page does not exist or you do not have access to it."), 404

    @app.errorhandler(413)
    def _413(_):
        return render_template("message.html", title="File too large", text="Upload a file smaller than 2 MB."), 413

    @app.errorhandler(400)
    def _400(e):
        return render_template("message.html", title="Request not accepted",
                               text="The form expired or was incomplete. Go back, reload the page and try again."), 400

    @app.get("/favicon.ico")
    def favicon():
        return app.send_static_file("favicon-32.png")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    # ------------------------------------------------------------- public pages
    @app.get("/")
    def home():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        return render_template("home.html")

    @app.get("/terms")
    def terms():
        return render_template("terms.html")

    @app.get("/privacy")
    def privacy():
        return render_template("privacy.html")

    @app.get("/help")
    def help_page():
        return render_template("help.html")

    # ------------------------------------------------------------- sign up / log in
    @app.route("/signup", methods=["GET", "POST"])
    def signup():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        form = {"email": ""}
        if request.method == "POST":
            email_addr = request.form.get("email", "").strip().lower()
            pw, pw2 = request.form.get("password", ""), request.form.get("password2", "")
            form["email"] = email_addr
            error = None
            if rate_limited("signup", 5, 3600):
                error = "Too many sign-ups from your network. Try again later."
            elif not EMAIL_RE.match(email_addr) or len(email_addr) > 255:
                error = "Enter a valid email address."
            elif pw != pw2:
                error = "The two passwords do not match."
            elif password_problem(pw, email_addr):
                error = password_problem(pw, email_addr)
            elif not request.form.get("terms"):
                error = "Please accept the terms to continue."
            elif User.query.filter_by(email=email_addr).first():
                error = "An account with this email already exists. Log in, or reset your password."
            if error:
                flash(error, "error")
                return render_template("signup.html", form=form), 400
            user = User(email=email_addr, password_hash=generate_password_hash(pw), accepted_terms_at=utcnow())
            db.session.add(user)
            db.session.commit()
            login_user(user)
            session.permanent = True
            send_verification(user)
            return redirect(url_for("verify_pending"))
        return render_template("signup.html", form=form)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        email_addr = ""
        if request.method == "POST":
            email_addr = request.form.get("email", "").strip().lower()
            pw = request.form.get("password", "")
            if rate_limited("login", 20, 900):
                flash("Too many attempts. Wait 15 minutes and try again.", "error")
                return render_template("login.html", email=email_addr), 429
            user = User.query.filter_by(email=email_addr).first()
            if user and user.locked_until and user.locked_until > utcnow():
                flash("This account is locked for 15 minutes after several wrong passwords. "
                      "You can reset your password instead.", "error")
                return render_template("login.html", email=email_addr), 429
            if not user or not check_password_hash(user.password_hash, pw):
                if user:
                    user.failed_logins += 1
                    if user.failed_logins >= 5:
                        user.locked_until, user.failed_logins = utcnow() + timedelta(minutes=15), 0
                    db.session.commit()
                else:
                    check_password_hash(generate_password_hash("x"), pw)  # same timing either way
                flash("Email or password is not correct.", "error")
                return render_template("login.html", email=email_addr), 401
            user.failed_logins, user.locked_until = 0, None
            db.session.commit()
            session.clear()
            login_user(user, remember=bool(request.form.get("remember")))
            session.permanent = True
            return redirect(safe_next(request.args.get("next")) or url_for("dashboard"))
        return render_template("login.html", email=email_addr)

    @app.post("/logout")
    def logout():
        logout_user()
        session.clear()
        flash("You are logged out.", "info")
        return redirect(url_for("login"))

    @app.get("/verify")
    @login_required
    def verify_pending():
        if current_user.email_verified:
            return redirect(url_for("dashboard"))
        return render_template("verify.html", dev_link=session.get("dev_link"), mail_ok=mail_configured())

    @app.post("/verify/resend")
    @login_required
    def verify_resend():
        if rate_limited("verify-resend", 3, 3600):
            flash("Please wait before asking for another email.", "error")
        else:
            send_verification(current_user)
            flash("We sent a new confirmation link.", "info")
        return redirect(url_for("verify_pending"))

    @app.get("/verify/<token>")
    def verify_email(token):
        data = read_token("verify", token, 48 * 3600)
        user = db.session.get(User, data["uid"]) if data else None
        if not user or user.email != data.get("email"):
            return render_template("message.html", title="Link not valid",
                                   text="This confirmation link is wrong or has expired. Log in and ask for a new one."), 400
        user.email_verified = True
        db.session.commit()
        session.pop("dev_link", None)
        flash("Your email address is confirmed.", "info")
        return redirect(url_for("dashboard") if current_user.is_authenticated else url_for("login"))

    @app.route("/forgot", methods=["GET", "POST"])
    def forgot():
        if request.method == "POST":
            email_addr = request.form.get("email", "").strip().lower()
            if not rate_limited("forgot", 5, 3600):
                user = User.query.filter_by(email=email_addr).first()
                if user:
                    token = make_token("reset", {"uid": user.id, "ph": user.password_hash[-16:]})
                    link = url_for("reset", token=token, _external=True)
                    sent = send_platform_mail(user.email, "Reset your password",
                                              f"Someone asked to reset the password for your {g.app_name} account.\n\n"
                                              f"Choose a new password here (valid for 1 hour, works once):\n{link}\n\n"
                                              "If this was not you, ignore this email. Your password stays the same.")
                    if not sent and app.config["DEV_MODE"]:
                        flash(f"Development mode, no mail server: {link}", "info")
            flash("If an account exists for that address, we have sent a reset link. Check your inbox and spam folder.",
                  "info")
            return redirect(url_for("forgot"))
        return render_template("forgot.html")

    @app.route("/reset/<token>", methods=["GET", "POST"])
    def reset(token):
        data = read_token("reset", token, 3600)
        user = db.session.get(User, data["uid"]) if data else None
        if not user or user.password_hash[-16:] != data.get("ph"):
            return render_template("message.html", title="Link not valid",
                                   text="This reset link is wrong, expired or already used. Ask for a new one."), 400
        if request.method == "POST":
            pw, pw2 = request.form.get("password", ""), request.form.get("password2", "")
            problem = "The two passwords do not match." if pw != pw2 else password_problem(pw, user.email)
            if problem:
                flash(problem, "error")
                return render_template("reset.html"), 400
            user.password_hash = generate_password_hash(pw)
            user.session_version += 1
            user.failed_logins, user.locked_until = 0, None
            user.email_verified = True  # they proved access to the inbox
            db.session.commit()
            logout_user()
            flash("Password changed. Log in with your new password.", "info")
            return redirect(url_for("login"))
        return render_template("reset.html")

    # ------------------------------------------------------------- dashboard
    @app.get("/dashboard")
    @login_required
    def dashboard():
        u = current_user
        counts = dict(db.session.query(Lead.status, func.count()).filter(Lead.user_id == u.id)
                      .group_by(Lead.status).all())
        cap = min(u.daily_limit, app.config["MAX_DAILY_LIMIT"])
        steps = setup_steps(u)
        due = (Lead.query.filter_by(user_id=u.id, status="sent")
               .filter(Lead.last_contact_at <= utcnow() - timedelta(days=u.followup_after_days)).count())
        jobs = Job.query.filter_by(user_id=u.id).order_by(Job.id.desc()).limit(5).all()
        return render_template("dashboard.html", counts=counts, total=sum(counts.values()), steps=steps,
                               steps_done=sum(1 for s in steps if s[1]), sent_today=engine.sent_today(u), cap=cap,
                               due=due, jobs=jobs, busy=user_busy(u.id))

    # ------------------------------------------------------------- find
    @app.route("/find", methods=["GET", "POST"])
    @login_required
    def find():
        form = {"location": request.form.get("location", ""), "keyword": request.form.get("keyword", ""),
                "max": request.form.get("max", "20")}
        if request.method == "POST":
            location, keyword = form["location"].strip(), form["keyword"].strip()
            if not location or not keyword or len(location) > 120 or len(keyword) > 60:
                flash("Enter a location and a type of business.", "error")
                return render_template("find.html", form=form, keywords=sorted(engine.cli.KEYWORD_TAGS)), 400
            if Job.query.filter_by(user_id=current_user.id, kind="find").filter(
                    Job.status.in_(("queued", "running"))).count():
                flash("A search is already running. Wait for it to finish.", "error")
                return redirect(url_for("activity"))
            job = queue_job(current_user.id, "find",
                            {"location": location, "keyword": keyword, "max": clamp(form["max"], 1, 100, 20)})
            return redirect(url_for("job_detail", job_id=job.id))
        return render_template("find.html", form=form, keywords=sorted(engine.cli.KEYWORD_TAGS))

    # ------------------------------------------------------------- leads
    @app.get("/leads")
    @login_required
    def leads():
        status = request.args.get("status", "")
        q_text = request.args.get("q", "").strip()
        page = clamp(request.args.get("page"), 1, 10000, 1)
        q = Lead.query.filter_by(user_id=current_user.id)
        if status in STATUS_LABELS:
            q = q.filter_by(status=status)
        if q_text:
            like = f"%{q_text}%"
            q = q.filter(or_(Lead.name.ilike(like), Lead.email.ilike(like), Lead.city.ilike(like),
                             Lead.keyword.ilike(like)))
        total = q.count()
        rows = q.order_by(Lead.id.desc()).offset((page - 1) * 50).limit(50).all()
        counts = dict(db.session.query(Lead.status, func.count()).filter(Lead.user_id == current_user.id)
                      .group_by(Lead.status).all())
        return render_template("leads.html", rows=rows, total=total, page=page, pages=max(1, -(-total // 50)),
                               status=status, q=q_text, counts=counts)

    @app.post("/leads/bulk")
    @login_required
    def leads_bulk():
        ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()]
        action = request.form.get("action")
        items = Lead.query.filter(Lead.user_id == current_user.id, Lead.id.in_(ids)).all() if ids else []
        if not items:
            flash("Select at least one business first.", "error")
            return redirect(request.referrer or url_for("leads"))
        if action == "skip":
            for l in items:
                if l.status in ("new", "no_email"):
                    l.status = "skipped"
            flash(f"{len(items)} marked as skipped. They will not be emailed.", "info")
        elif action == "restore":
            for l in items:
                if l.status in ("skipped", "in_sheet"):
                    l.status = "new" if l.email else "no_email"
            flash("Moved back to the list.", "info")
        elif action == "delete":
            for l in items:
                db.session.delete(l)
            flash(f"{len(items)} deleted.", "info")
        elif action == "send":
            ready = [l.id for l in items if l.status == "new"]
            if not ready:
                flash("None of the selected businesses are ready to send.", "error")
            else:
                db.session.commit()
                return redirect(url_for("send", ids=",".join(map(str, ready))))
        db.session.commit()
        return redirect(request.referrer or url_for("leads"))

    @app.route("/leads/<int:lead_id>", methods=["GET", "POST"])
    @login_required
    def lead_detail(lead_id):
        lead = own_lead(lead_id)
        if request.method == "POST":
            new_email = request.form.get("email", "").strip().lower() or None
            if new_email and not EMAIL_RE.match(new_email):
                flash("That email address does not look right.", "error")
                return redirect(url_for("lead_detail", lead_id=lead.id))
            lead.name = request.form.get("name", lead.name).strip()[:255] or lead.name
            lead.contact_name = request.form.get("contact_name", "").strip()[:120]
            lead.website = request.form.get("website", "").strip()[:500]
            lead.phone = request.form.get("phone", "").strip()[:80]
            lead.personal_line = request.form.get("personal_line", "").strip()
            if lead.status in ("new", "no_email"):
                lead.email = new_email
                lead.status = "new" if new_email else "no_email"
            db.session.commit()
            flash("Saved.", "info")
            return redirect(url_for("lead_detail", lead_id=lead.id))
        subject, body = engine.render(current_user, lead, current_user.tpl_first, current_user.tpl_subject)
        return render_template("lead.html", lead=lead, subject=subject, body=body,
                               has_ai=bool(current_user.gemini_key_enc))

    @app.post("/leads/<int:lead_id>/write-line")
    @login_required
    def lead_write_line(lead_id):
        lead = own_lead(lead_id)
        if rate_limited(f"ai-{current_user.id}", 20, 600):
            flash("Please wait a few minutes before writing more lines.", "error")
            return redirect(url_for("lead_detail", lead_id=lead.id))
        line, by_ai = engine.personal_line(current_user, lead)
        lead.personal_line = line
        db.session.commit()
        flash("Personal line written by AI." if by_ai else
              "AI was not available, so a standard line was used. Add a Google AI key in Settings for better lines.",
              "info")
        return redirect(url_for("lead_detail", lead_id=lead.id))

    @app.post("/leads/<int:lead_id>/<action>")
    @login_required
    def lead_action(lead_id, action):
        lead = own_lead(lead_id)
        if action == "skip" and lead.status in ("new", "no_email"):
            lead.status = "skipped"
        elif action == "restore" and lead.status in ("skipped", "in_sheet"):
            lead.status = "new" if lead.email else "no_email"
        elif action == "replied" and lead.status == "sent":
            lead.status = "replied"
        elif action == "do-not-contact":
            if lead.email:
                engine.suppress(current_user, lead.email, "manual")
            lead.status = "unsubscribed"
        elif action == "delete":
            db.session.delete(lead)
            db.session.commit()
            flash("Deleted.", "info")
            return redirect(url_for("leads"))
        else:
            abort(404)
        db.session.commit()
        return redirect(url_for("lead_detail", lead_id=lead.id))

    @app.route("/leads/import", methods=["GET", "POST"])
    @login_required
    def leads_import():
        if request.method == "POST":
            f = request.files.get("file")
            if not f or not f.filename.lower().endswith(".csv"):
                flash("Choose a .csv file.", "error")
                return redirect(url_for("leads_import"))
            text = f.read().decode("utf-8-sig", "ignore")
            reader = csv.DictReader(io.StringIO(text))
            cols = {c.strip().lower(): c for c in (reader.fieldnames or [])}
            if "name" not in cols:
                flash("The file needs a 'name' column. See the example below.", "error")
                return redirect(url_for("leads_import"))
            added = skipped = 0
            for row in reader:
                get = (lambda k: (row.get(cols[k]) or "").strip() if k in cols else "")
                name = get("name")[:255]
                mail = (get("email").lower() or None)
                if not name or (mail and not EMAIL_RE.match(mail)):
                    skipped += 1
                    continue
                if mail and Lead.query.filter_by(user_id=current_user.id, email=mail).first():
                    skipped += 1
                    continue
                db.session.add(Lead(user_id=current_user.id, name=name, email=mail, website=get("website")[:500],
                                    contact_name=get("contact_name")[:120], city=get("city")[:120],
                                    keyword=get("keyword")[:120], phone=get("phone")[:80],
                                    country=get("country")[:80], website_summary=get("about")[:1200],
                                    source="import", status="new" if mail else "no_email"))
                added += 1
                if added >= 2000:
                    break
            db.session.commit()
            flash(f"Imported {added} businesses. Skipped {skipped} (duplicates or missing details).", "info")
            return redirect(url_for("leads"))
        return render_template("import.html")

    @app.get("/leads/export")
    @login_required
    def leads_export():
        out = io.StringIO()
        w = csv.writer(out)
        cols = ["name", "email", "contact_name", "website", "phone", "city", "country", "keyword", "status",
                "first_sent_at", "followups", "personal_line"]
        w.writerow(cols)
        for l in Lead.query.filter_by(user_id=current_user.id).order_by(Lead.id):
            w.writerow([STATUS_LABELS.get(l.status, l.status) if c == "status" else (getattr(l, c) or "")
                        for c in cols])
        return Response(out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=leads.csv"})

    # ------------------------------------------------------------- send
    @app.route("/send", methods=["GET", "POST"])
    @login_required
    def send():
        u = current_user
        cap = min(u.daily_limit, app.config["MAX_DAILY_LIMIT"])
        left = engine.budget_left(u, app.config["MAX_DAILY_LIMIT"])
        ids = [int(x) for x in request.values.get("ids", "").split(",") if x.isdigit()]
        q = Lead.query.filter_by(user_id=u.id, status="new").filter(Lead.email.isnot(None))
        if ids:
            q = q.filter(Lead.id.in_(ids))
        ready = q.count()
        blockers = []
        if not u.email_verified:
            blockers.append(("Confirm your email address first.", url_for("verify_pending")))
        if not u.gmail_verified_at:
            blockers.append(("Connect your Gmail first.", url_for("settings", section="gmail")))
        if not (u.sender_name and u.company_name):
            blockers.append(("Add your name and company first.", url_for("settings", section="profile")))
        if request.method == "POST":
            if blockers:
                flash(blockers[0][0], "error")
                return redirect(url_for("send"))
            if not request.form.get("confirm"):
                flash("Tick the box to confirm you checked the preview.", "error")
                return redirect(url_for("send", ids=",".join(map(str, ids))))
            if user_busy(u.id):
                flash("Another task is running. Your emails will start when it finishes.", "info")
            n = clamp(request.form.get("limit"), 1, max(1, left), max(1, left))
            job = queue_job(u.id, "send", {"limit": n, "lead_ids": ids or None})
            return redirect(url_for("job_detail", job_id=job.id))
        preview = None
        first = q.order_by(Lead.id).first()
        if first and request.args.get("preview") == "1":
            engine.ensure_personal_line(u, first)
        if first:
            preview = (first, *engine.render(u, first, u.tpl_first, u.tpl_subject))
        return render_template("send.html", ready=ready, left=left, cap=cap, sent_today=engine.sent_today(u),
                               preview=preview, blockers=blockers, ids=",".join(map(str, ids)),
                               default_n=min(ready, left))

    @app.post("/followup")
    @login_required
    def followup():
        if not current_user.gmail_verified_at:
            flash("Connect your Gmail first.", "error")
            return redirect(url_for("settings", section="gmail"))
        job = queue_job(current_user.id, "followup")
        return redirect(url_for("job_detail", job_id=job.id))

    @app.post("/sync")
    @login_required
    def sync():
        job = queue_job(current_user.id, "sync")
        return redirect(url_for("job_detail", job_id=job.id))

    # ------------------------------------------------------------- activity
    @app.get("/activity")
    @login_required
    def activity():
        jobs = Job.query.filter_by(user_id=current_user.id).order_by(Job.id.desc()).limit(100).all()
        return render_template("activity.html", jobs=jobs)

    @app.get("/activity/<int:job_id>")
    @login_required
    def job_detail(job_id):
        job = Job.query.filter_by(id=job_id, user_id=current_user.id).first_or_404()
        return render_template("job.html", job=job, params=json.loads(job.params or "{}"))

    @app.get("/activity/<int:job_id>.json")
    @login_required
    def job_json(job_id):
        job = Job.query.filter_by(id=job_id, user_id=current_user.id).first_or_404()
        return {"status": job.status, "summary": job.summary, "log": job.log or ""}

    @app.post("/activity/<int:job_id>/cancel")
    @login_required
    def job_cancel(job_id):
        job = Job.query.filter_by(id=job_id, user_id=current_user.id).first_or_404()
        if job.status in ("queued", "running"):
            if job.status == "queued":
                job.finished_at = utcnow()
                job.summary = "Cancelled before it started."
            job.status = "cancelled"
            db.session.commit()
            flash("Stopping. Emails already sent stay sent.", "info")
        return redirect(url_for("job_detail", job_id=job.id))

    # ------------------------------------------------------------- settings
    SECTIONS = [("profile", "Profile"), ("gmail", "Gmail"), ("ai", "AI writing"), ("email", "Email content"),
                ("sending", "Sending rules"), ("sheet", "Google Sheet"), ("contacts", "Do not contact"),
                ("account", "Account")]

    @app.get("/settings")
    @login_required
    def settings_root():
        return redirect(url_for("settings", section="profile"))

    @app.route("/settings/<section>", methods=["GET", "POST"])
    @login_required
    def settings(section):
        if section not in dict(SECTIONS):
            abort(404)
        u = current_user
        f = request.form
        if request.method == "POST":
            error = None
            if section == "profile":
                u.sender_name = f.get("sender_name", "").strip()[:120]
                u.sender_title = f.get("sender_title", "").strip()[:120]
                u.company_name = f.get("company_name", "").strip()[:160]
                u.company_description = f.get("company_description", "").strip()[:400]
                if not (u.sender_name and u.company_name):
                    error = "Your name and company name are needed for the email signature."
            elif section == "gmail":
                if f.get("disconnect"):
                    u.gmail_address, u.gmail_app_password_enc, u.gmail_verified_at = "", "", None
                else:
                    addr = f.get("gmail_address", "").strip().lower()
                    pw = f.get("gmail_app_password", "").replace(" ", "").strip()
                    if not pw and addr == u.gmail_address:
                        pw = decrypt(u.gmail_app_password_enc)
                    if not EMAIL_RE.match(addr):
                        error = "Enter your Gmail address."
                    elif len(pw) != 16 or not pw.isalpha():
                        error = "The App Password has 16 letters (spaces are fine). It is not your normal password."
                    elif rate_limited(f"gmail-test-{u.id}", 6, 900):
                        error = "Too many attempts. Wait 15 minutes."
                    else:
                        error = engine.test_gmail(addr, pw)
                    if not error:
                        u.gmail_address, u.gmail_app_password_enc, u.gmail_verified_at = addr, encrypt(pw), utcnow()
            elif section == "ai":
                if f.get("remove"):
                    u.gemini_key_enc = ""
                else:
                    key = f.get("gemini_key", "").strip()
                    model = f.get("gemini_model", "gemini-flash-latest").strip() or "gemini-flash-latest"
                    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", model):
                        error = "Model name is not valid."
                    elif key:
                        error = engine.test_gemini(key, model)
                        if not error:
                            u.gemini_key_enc = encrypt(key)
                    if not error:
                        u.gemini_model = model
                        u.line_pattern = f.get("line_pattern", "").strip() or DEFAULT_LINE_PATTERN
                        u.line_example = f.get("line_example", "").strip()[:1000]
            elif section == "email":
                if f.get("reset"):
                    u.tpl_subject, u.tpl_first = DEFAULT_SUBJECT, DEFAULT_FIRST
                    u.tpl_follow1, u.tpl_follow2 = DEFAULT_FOLLOW1, DEFAULT_FOLLOW2
                else:
                    vals = {k: f.get(k, "").replace("\r\n", "\n").strip()
                            for k in ("tpl_subject", "tpl_first", "tpl_follow1", "tpl_follow2")}
                    if not vals["tpl_subject"] or not vals["tpl_first"]:
                        error = "The subject and first email cannot be empty."
                    for v in vals.values():
                        error = error or template_problem(v)
                    if not error:
                        for k, v in vals.items():
                            setattr(u, k, v)
            elif section == "sending":
                cap = app.config["MAX_DAILY_LIMIT"]
                u.daily_limit = clamp(f.get("daily_limit"), 1, cap, 10)
                u.min_delay = clamp(f.get("min_delay"), 30, 600, 45)
                u.max_delay = clamp(f.get("max_delay"), u.min_delay, 900, 120)
                u.followup_after_days = clamp(f.get("followup_after_days"), 2, 30, 4)
                u.max_followups = clamp(f.get("max_followups"), 0, 2, 2)
                u.auto_run = bool(f.get("auto_run"))
                u.auto_hour = clamp(f.get("auto_hour"), 0, 23, 10)
                if u.auto_run and not u.gmail_verified_at:
                    u.auto_run, error = False, "Connect Gmail before turning on the daily run."
            elif section == "sheet":
                if f.get("disconnect"):
                    u.sheet_url = u.sheet_token = ""
                else:
                    url = f.get("sheet_url", "").strip()
                    if url and not re.match(r"^https://script\.google\.com/macros/s/[\w-]+/exec$", url):
                        error = "Paste the Web app URL. It starts with https://script.google.com/macros/s/ and ends with /exec."
                    else:
                        u.sheet_url = url
                        if not u.sheet_token:
                            u.sheet_token = "lm-" + os.urandom(12).hex()
            elif section == "contacts":
                if f.get("remove"):
                    Suppression.query.filter_by(user_id=u.id, id=clamp(f.get("remove"), 0, 10**9, 0)).delete()
                else:
                    added = 0
                    for addr in re.split(r"[\s,;]+", f.get("emails", "").lower()):
                        if EMAIL_RE.match(addr):
                            engine.suppress(u, addr, "manual")
                            added += 1
                    db.session.flush()
                    flash(f"{added} addresses added." if added else "No valid email addresses found.", "info")
            elif section == "account":
                return account_action(u)
            if error:
                db.session.rollback()
                flash(error, "error")
            else:
                db.session.commit()
                if section not in ("contacts",):
                    flash("Saved.", "info")
                if request.form.get("next_step"):
                    return redirect(request.form["next_step"])
            return redirect(url_for("settings", section=section))
        extra = {}
        if section == "contacts":
            extra["supp"] = Suppression.query.filter_by(user_id=u.id).order_by(Suppression.id.desc()).limit(500).all()
        if section == "sheet":
            with open(os.path.join(HERE, "sheet_script.gs"), encoding="utf-8") as fh:
                extra["script"] = fh.read().replace("PASTE_TOKEN_HERE", u.sheet_token or "save-first")
        return render_template("settings.html", section=section, sections=SECTIONS, u=u,
                               placeholders=engine.PLACEHOLDERS, max_cap=app.config["MAX_DAILY_LIMIT"],
                               has_gemini=bool(u.gemini_key_enc), **extra)

    def account_action(u):
        f = request.form
        action = f.get("action")
        if not check_password_hash(u.password_hash, f.get("current_password", "")):
            flash("Your current password is not correct.", "error")
            return redirect(url_for("settings", section="account"))
        if action == "password":
            pw, pw2 = f.get("password", ""), f.get("password2", "")
            problem = "The two new passwords do not match." if pw != pw2 else password_problem(pw, u.email)
            if problem:
                flash(problem, "error")
                return redirect(url_for("settings", section="account"))
            u.password_hash = generate_password_hash(pw)
            u.session_version += 1
            db.session.commit()
            login_user(u)
            flash("Password changed. Other devices are logged out.", "info")
        elif action == "logout_all":
            u.session_version += 1
            db.session.commit()
            login_user(u)
            flash("All other sessions are logged out.", "info")
        elif action == "delete":
            if f.get("confirm_text", "").strip().upper() != "DELETE":
                flash("Type DELETE to confirm.", "error")
                return redirect(url_for("settings", section="account"))
            for model in (SendEvent, Job, Suppression, Lead):
                model.query.filter_by(user_id=u.id).delete()
            db.session.delete(u)
            db.session.commit()
            logout_user()
            session.clear()
            flash("Your account and all its data were deleted.", "info")
            return redirect(url_for("home"))
        return redirect(url_for("settings", section="account"))

    @app.get("/settings/account/export")
    @login_required
    def account_export():
        u = current_user
        data = {
            "account": {"email": u.email, "created_at": str(u.created_at), "sender_name": u.sender_name,
                        "company_name": u.company_name, "gmail_address": u.gmail_address},
            "templates": {"subject": u.tpl_subject, "first": u.tpl_first, "follow1": u.tpl_follow1,
                          "follow2": u.tpl_follow2},
            "leads": [{c.name: str(getattr(l, c.name) or "") for c in Lead.__table__.columns if c.name != "user_id"}
                      for l in Lead.query.filter_by(user_id=u.id)],
            "do_not_contact": [s.email for s in Suppression.query.filter_by(user_id=u.id)],
        }
        return Response(json.dumps(data, indent=2), mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename=my-data.json"})


app = create_app() if os.environ.get("CREATE_APP", "1") == "1" else None

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
