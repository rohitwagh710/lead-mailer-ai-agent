"""The agent's work, per user: find businesses, write personal lines, send, check replies, follow up, sync sheet.

Every function receives the user and a JobContext. Nothing here reads another user's data.
Search and website scraping are reused from ../agent.py (the command-line version).
"""
import email.utils
import imaplib
import json
import random
import re
import smtplib
import sys
import time
from datetime import timedelta
from email.mime.text import MIMEText
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import agent as cli  # noqa: E402  (geocode, overpass, website email finder)

from models import Lead, SendEvent, Suppression, db, utcnow  # noqa: E402
from security import decrypt  # noqa: E402

UNSUBSCRIBE_FOOTER = ("\n\n--\nIf you'd rather not hear from us, just reply with \"unsubscribe\" "
                      "and we won't email you again.")
PLACEHOLDERS = ["greeting", "business_name", "contact_name", "city", "keyword", "website", "sender_name",
                "sender_title", "company_name", "company_description", "personal_line"]


class Cancelled(Exception):
    pass


class JobContext:
    """Lets a job write progress lines the user sees on the Activity page, and stop when cancelled."""

    def __init__(self, job):
        self.job = job

    def log(self, line):
        self.job.log = (self.job.log or "") + line + "\n"
        db.session.commit()

    def check(self):
        db.session.refresh(self.job, ["status"])
        if self.job.status == "cancelled":
            raise Cancelled()

    def sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.check()
            time.sleep(min(3, max(0, end - time.time())))


# ------------------------------------------------------------------ helpers
def sent_today(user):
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return SendEvent.query.filter(SendEvent.user_id == user.id, SendEvent.created_at >= start).count()


def is_suppressed(user, addr):
    return Suppression.query.filter_by(user_id=user.id, email=(addr or "").lower()).first() is not None


def suppress(user, addr, reason):
    addr = (addr or "").lower().strip()
    if addr and not is_suppressed(user, addr):
        db.session.add(Suppression(user_id=user.id, email=addr, reason=reason))


class SafeDict(dict):
    def __missing__(self, key):
        return ""


def gmail_creds(user):
    pw = decrypt(user.gmail_app_password_enc).replace(" ", "")
    if not user.gmail_address or not pw:
        raise RuntimeError("Gmail is not connected. Open Settings > Gmail.")
    return user.gmail_address, pw


def test_gmail(address, app_password):
    """Log in to Gmail with the App Password. Returns None if OK, else a readable error."""
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(address, app_password.replace(" ", ""))
        return None
    except smtplib.SMTPAuthenticationError:
        return ("Gmail did not accept this address and App Password. Check that 2-Step Verification is on "
                "and that you copied the 16-letter App Password, not your normal password.")
    except Exception as ex:  # network etc.
        return f"Could not reach Gmail ({type(ex).__name__}). Try again in a minute."


# ------------------------------------------------------------------ AI
def ai_complete(user, prompt):
    key = decrypt(user.gemini_key_enc)
    if not key:
        return ""
    return cli.ai_complete({"GEMINI_API_KEY": key, "GEMINI_MODEL": user.gemini_model or "gemini-flash-latest"},
                           prompt)


def test_gemini(key, model):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        r = requests.post(url, headers={"x-goog-api-key": key}, timeout=60,
                          json={"contents": [{"parts": [{"text": "Reply with the word OK."}]}]})
    except requests.RequestException as ex:
        return f"Could not reach Google AI ({type(ex).__name__})."
    if r.status_code in (400, 401, 403):
        return "Google did not accept this API key."
    if r.status_code == 404:
        return f"The model '{model}' is not available for this key. Use gemini-flash-latest."
    if r.status_code == 429:
        return None  # key is valid, just busy / rate limited
    return None if r.ok else f"Google AI returned an error ({r.status_code})."


def fallback_line(lead):
    kw = (lead.keyword or "").lower().strip()
    field = cli.DOMAIN_FALLBACK.get(kw, kw)
    if not field:
        return (f"Given the work {lead.name} does, I believe there could be opportunities to add value through "
                "automation of repetitive administrative tasks, client communication, documentation and reporting.")
    tasks = cli.DOMAIN_TASKS.get(field, "repetitive administrative tasks, client communication, documentation "
                                        "and reporting")
    return (f"Given {lead.name}'s work in {field}, I believe there could be opportunities to add value through "
            f"automation of {tasks}.")


def personal_line(user, lead):
    """One sentence written for this business, following the user's own pattern."""
    example = f'\nExample written by the sender:\n"{user.line_example}"\n' if user.line_example else ""
    prompt = f"""You help write a B2B cold email from {user.company_name or 'our company'}
({user.company_description or 'a services company'}). Write exactly ONE sentence for the email, in this pattern:

"{user.line_pattern}"
{example}
Rules: describe their field accurately using only the information below; tasks must be realistic for that
industry; plain British English; no exaggeration, no invented facts, no quotes, no emojis; output only the sentence.

Business name: {lead.name}
Category: {lead.keyword or 'unknown'}
City: {lead.city or 'unknown'}
From their website: {lead.website_summary or 'n/a'}"""
    text = ai_complete(user, prompt)
    text = text.split("\n")[0].strip() if text else ""
    if text and lead.name.split()[0].lower() in text.lower():
        return text, True
    return fallback_line(lead), False


def render(user, lead, template, subject_tpl=None):
    values = SafeDict(
        business_name=lead.name, contact_name=lead.contact_name or "", city=lead.city or "",
        keyword=lead.keyword or "", website=lead.website or "", sender_name=user.sender_name,
        sender_title=user.sender_title, company_name=user.company_name,
        company_description=user.company_description, personal_line=lead.personal_line or fallback_line(lead),
        greeting=f"Hi {lead.contact_name}," if lead.contact_name else f"Hi {lead.name} team,",
    )
    body = re.sub(r"\n{3,}", "\n\n", template.format_map(values)).strip() + UNSUBSCRIBE_FOOTER
    subject = (subject_tpl or "").format_map(values).strip()
    return subject, body


def ensure_personal_line(user, lead):
    if not lead.personal_line:
        lead.personal_line, _ = personal_line(user, lead)
        db.session.commit()


# ------------------------------------------------------------------ FIND
def job_find(user, ctx, params):
    location, keyword = params["location"].strip(), params["keyword"].strip()
    want = max(1, min(int(params.get("max", 20)), 100))
    ctx.log(f"Locating {location} ...")
    try:
        bbox, display = cli.geocode(location)
    except SystemExit:
        raise RuntimeError(f"Location not found: {location}. Try adding the country, e.g. 'Bristol, UK'.")
    ctx.log(f"Area: {display}")
    parts = [p.strip() for p in display.split(",")]
    city = parts[0].replace("City of ", "")
    country = parts[-1] if parts else ""
    if country == "United Kingdom":
        country = "UK"

    ctx.log(f"Searching OpenStreetMap for '{keyword}' ...")
    elements = cli.overpass(cli.build_overpass_query(keyword, bbox, want))
    if elements is None:
        ctx.log("Main search servers are busy. Using the backup search ...")
        elements = cli.nominatim_search(keyword, location, bbox, want * 3)
    elements = [e for e in (elements or []) if (e.get("tags") or {}).get("name")]
    ctx.log(f"{len(elements)} places found. Checking websites for email addresses ...")

    saved = with_email = 0
    for el in elements:
        if saved >= want:
            break
        ctx.check()
        t = el["tags"]
        source_id = f"{el.get('type')}/{el.get('id')}"
        if Lead.query.filter_by(user_id=user.id, source_id=source_id).first():
            continue
        website = t.get("website") or t.get("contact:website") or t.get("url") or ""
        mail = cli.clean_email(t.get("email") or t.get("contact:email") or "")
        summary = ""
        if website:
            found, summary = cli.find_email_on_website(website)
            mail = mail or found
        if mail and Lead.query.filter_by(user_id=user.id, email=mail).first():
            continue
        address = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street"), t.get("addr:postcode")) if x)
        db.session.add(Lead(
            user_id=user.id, name=t["name"][:255], keyword=keyword, city=city, country=country,
            website=website[:500], email=mail, phone=(t.get("phone") or t.get("contact:phone") or "")[:80],
            address=address[:300], source="openstreetmap", source_id=source_id,
            status="new" if mail else "no_email", website_summary=summary))
        db.session.commit()
        saved += 1
        with_email += bool(mail)
        ctx.log(f"  {'found' if mail else 'no email'}  {t['name']}" + (f"  <{mail}>" if mail else ""))
    return f"Saved {saved} businesses, {with_email} with an email address."


# ------------------------------------------------------------------ SEND
class Mailer:
    def __init__(self, user):
        self.user = user
        self.address, pw = gmail_creds(user)
        self.smtp = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60)
        self.smtp.login(self.address, pw)

    def send(self, to, subject, body, reply_to_id=None):
        msg = MIMEText(body, "plain", "utf-8")
        msg["From"] = email.utils.formataddr((self.user.sender_name or self.address, self.address))
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid(domain=self.address.split("@")[1])
        msg["List-Unsubscribe"] = f"<mailto:{self.address}?subject=unsubscribe>"
        if reply_to_id:
            msg["In-Reply-To"] = reply_to_id
            msg["References"] = reply_to_id
        self.smtp.sendmail(self.address, [to], msg.as_string())
        return msg["Message-ID"]

    def close(self):
        try:
            self.smtp.quit()
        except Exception:
            pass


def _key_email(addr):
    addr = (addr or "").strip().lower()
    return "e:" + addr if "@" in addr else None


def _key_site(url):
    url = re.sub(r"^https?://", "", (url or "").strip().lower()).removeprefix("www.").split("/")[0]
    return "w:" + url if "." in url else None


SHEET_NOT_CONTACTED = ("", "ready for outreach", "email not found", "skipped")


def sheet_contacted_keys(user, ctx):
    """Emails and websites the user's Google Sheet shows as already contacted (by the app or by hand)."""
    if not user.sheet_url or not user.sheet_token:
        return set()
    try:
        r = requests.get(user.sheet_url, params={"token": user.sheet_token}, timeout=60)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(data.get("error") or "no data")
    except Exception as ex:
        ctx.log(f"Could not read your Google Sheet ({ex}). Continuing without the sheet check.")
        return set()
    keys = set()
    for row in data.get("rows", []):
        if (row.get("status") or "").strip().lower() in SHEET_NOT_CONTACTED:
            continue
        keys.update(k for k in (_key_email(row.get("email")), _key_site(row.get("website"))) if k)
    return keys


def skip_already_in_sheet(user, ctx, lead_ids=None):
    keys = sheet_contacted_keys(user, ctx)
    if not keys:
        return 0
    q = Lead.query.filter_by(user_id=user.id, status="new")
    if lead_ids:
        q = q.filter(Lead.id.in_(lead_ids))
    skipped = 0
    for lead in q:
        if _key_email(lead.email) in keys or (lead.website and _key_site(lead.website) in keys):
            lead.status = "in_sheet"
            skipped += 1
            ctx.log(f"  skipped  {lead.name}: already contacted according to your Google Sheet")
    db.session.commit()
    return skipped


def budget_left(user, cap):
    return max(0, min(user.daily_limit, cap) - sent_today(user))


def job_send(user, ctx, params, cap):
    left = budget_left(user, cap)
    if left <= 0:
        return f"Daily limit of {min(user.daily_limit, cap)} emails already reached. Nothing sent."
    want = int(params.get("limit") or left)
    in_sheet = skip_already_in_sheet(user, ctx, params.get("lead_ids"))
    if in_sheet:
        ctx.log(f"{in_sheet} skipped because your Google Sheet shows them as already contacted.")
    q = Lead.query.filter_by(user_id=user.id, status="new").filter(Lead.email.isnot(None))
    if params.get("lead_ids"):
        q = q.filter(Lead.id.in_(params["lead_ids"]))
    leads = q.order_by(Lead.id).limit(min(want, left)).all()
    if not leads:
        return "No leads are ready to send."
    ctx.log(f"Sending up to {len(leads)} emails. Sent today before this: {sent_today(user)}.")
    mailer = Mailer(user)
    sent = 0
    try:
        for i, lead in enumerate(leads):
            ctx.check()
            if is_suppressed(user, lead.email):
                lead.status = "unsubscribed"
                db.session.commit()
                continue
            ensure_personal_line(user, lead)
            subject, body = render(user, lead, user.tpl_first, user.tpl_subject)
            try:
                msg_id = mailer.send(lead.email, subject, body)
            except smtplib.SMTPRecipientsRefused:
                lead.status = "bounced"
                suppress(user, lead.email, "bounce")
                db.session.commit()
                ctx.log(f"  rejected  {lead.email}")
                continue
            now = utcnow()
            lead.status, lead.subject, lead.message_id = "sent", subject, msg_id
            lead.first_sent_at = lead.last_contact_at = now
            db.session.add(SendEvent(user_id=user.id, lead_id=lead.id, kind="first"))
            db.session.commit()
            sent += 1
            ctx.log(f"  sent  {lead.name}  <{lead.email}>")
            if i < len(leads) - 1:
                wait = random.randint(user.min_delay, max(user.min_delay, user.max_delay))
                ctx.log(f"  waiting {wait}s before the next email")
                ctx.sleep(wait)
    finally:
        mailer.close()
    return f"Sent {sent} emails."


# ------------------------------------------------------------------ INBOX + FOLLOW-UP
def check_inbox(user, ctx):
    address, pw = gmail_creds(user)
    M = imaplib.IMAP4_SSL("imap.gmail.com")
    M.login(address, pw)
    M.select("INBOX", readonly=True)
    since = (utcnow() - timedelta(days=60)).strftime("%d-%b-%Y")
    leads = {l.email: l for l in Lead.query.filter_by(user_id=user.id, status="sent")}
    replied = bounced = unsub = 0
    for addr, lead in leads.items():
        ctx.check()
        typ, data = M.search(None, f'(FROM "{addr}" SINCE {since})')
        ids = data[0].split() if typ == "OK" else []
        if not ids:
            continue
        is_unsub = False
        for mid in ids[-3:]:
            _, msg_data = M.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT)] BODY.PEEK[TEXT]<0.500>)")
            blob = b" ".join(p[1] for p in msg_data if isinstance(p, tuple)).decode("utf-8", "ignore").lower()
            if any(w in blob for w in ("unsubscribe", "remove me", "stop emailing")):
                is_unsub = True
        if is_unsub:
            suppress(user, addr, "unsubscribe")
            lead.status = "unsubscribed"
            unsub += 1
        else:
            lead.status = "replied"
            replied += 1
    typ, data = M.search(None, f'(OR FROM "mailer-daemon" FROM "postmaster" SINCE {since})')
    for mid in (data[0].split() if typ == "OK" else []):
        _, msg_data = M.fetch(mid, "(BODY.PEEK[TEXT]<0.4000>)")
        text = b" ".join(p[1] for p in msg_data if isinstance(p, tuple)).decode("utf-8", "ignore").lower()
        for addr, lead in leads.items():
            if addr in text and lead.status == "sent":
                suppress(user, addr, "bounce")
                lead.status = "bounced"
                bounced += 1
    db.session.commit()
    M.logout()
    ctx.log(f"Inbox checked: {replied} replied, {bounced} bounced, {unsub} unsubscribed.")


def job_followup(user, ctx, params, cap):
    check_inbox(user, ctx)
    templates = [t for t in (user.tpl_follow1, user.tpl_follow2) if (t or "").strip()][:user.max_followups]
    cutoff = utcnow() - timedelta(days=user.followup_after_days)
    due = (Lead.query.filter_by(user_id=user.id, status="sent")
           .filter(Lead.last_contact_at <= cutoff).order_by(Lead.last_contact_at).all())
    left = budget_left(user, cap)
    mailer = None
    sent = 0
    try:
        for lead in due:
            ctx.check()
            if lead.followups >= len(templates):
                lead.status = "done"
                db.session.commit()
                continue
            if sent >= left:
                ctx.log("Daily limit reached. Remaining follow-ups will go next time.")
                break
            if is_suppressed(user, lead.email):
                lead.status = "unsubscribed"
                db.session.commit()
                continue
            mailer = mailer or Mailer(user)
            _, body = render(user, lead, templates[lead.followups])
            subject = lead.subject if (lead.subject or "").lower().startswith("re:") else f"Re: {lead.subject}"
            mailer.send(lead.email, subject, body, reply_to_id=lead.message_id)
            lead.followups += 1
            lead.last_contact_at = utcnow()
            if lead.followups == 1:
                lead.followup1_at = lead.last_contact_at
            else:
                lead.followup2_at = lead.last_contact_at
            db.session.add(SendEvent(user_id=user.id, lead_id=lead.id, kind=f"followup{lead.followups}"))
            db.session.commit()
            sent += 1
            ctx.log(f"  follow-up {lead.followups} sent  {lead.name}")
            ctx.sleep(random.randint(user.min_delay, max(user.min_delay, user.max_delay)))
    finally:
        if mailer:
            mailer.close()
    return f"Inbox checked. Sent {sent} follow-ups."


# ------------------------------------------------------------------ GOOGLE SHEET
SHEET_STATUS = {"new": "Ready for Outreach", "no_email": "Email Not Found", "replied": "Replied",
                "bounced": "Email Bounced", "unsubscribed": "Unsubscribed", "done": "No Response",
                "skipped": "Skipped"}


def sheet_status(lead):
    if lead.status == "sent":
        return f"Follow-up {lead.followups} Sent" if lead.followups else "Email Sent"
    return SHEET_STATUS.get(lead.status, lead.status)


def lead_row(lead):
    d = (lambda x: x.strftime("%d-%b-%Y") if x else "")
    return {"Company Name": lead.name, "Website Link": lead.website or "", "Contact Person": lead.contact_name or "",
            "Industry": (lead.keyword or "").title(), "Email": lead.email or "Not Available",
            "Phone": lead.phone or "", "Lead Source": "Lead Mailer (OpenStreetMap)", "Country": lead.country or "",
            "Date Contacted": d(lead.first_sent_at), "Follow-up 1": d(lead.followup1_at),
            "Follow-up 2": d(lead.followup2_at), "Status": sheet_status(lead),
            "Remarks": ("Contacted by Lead Mailer. " + (lead.personal_line or "")).strip()}


def job_sync(user, ctx, params):
    if not user.sheet_url or not user.sheet_token:
        return "Google Sheet is not connected."
    # leads skipped because of the sheet are left out, so the sheet keeps its own status for them
    rows = [lead_row(l) for l in Lead.query.filter_by(user_id=user.id).filter(Lead.email.isnot(None),
                                                                            Lead.status != "in_sheet")]
    r = requests.post(user.sheet_url, json={"token": user.sheet_token, "rows": rows}, timeout=120)
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("The sheet address did not answer correctly. Check the Web app URL and that access "
                           "is set to 'Anyone'.")
    if not data.get("ok"):
        raise RuntimeError(f"Google Sheet said: {data.get('error')}")
    return f"Google Sheet updated: {data.get('added', 0)} new rows, {data.get('updated', 0)} updated."


def run_job(job, user, cap):
    ctx = JobContext(job)
    params = json.loads(job.params or "{}")
    if job.kind == "find":
        summary = job_find(user, ctx, params)
    elif job.kind == "send":
        summary = job_send(user, ctx, params, cap)
    elif job.kind == "followup":
        summary = job_followup(user, ctx, params, cap)
    elif job.kind == "sync":
        summary = job_sync(user, ctx, params)
    else:
        raise RuntimeError(f"Unknown job {job.kind}")
    if job.kind in ("find", "send", "followup") and user.sheet_url:
        try:
            summary += " " + job_sync(user, ctx, {})
        except Exception as ex:
            ctx.log(f"Sheet update failed: {ex}")
    return summary
