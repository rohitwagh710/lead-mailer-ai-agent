"""Database tables. Every row that belongs to a person carries user_id, and every query filters on it."""
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


DEFAULT_SUBJECT = "AI automation for {business_name}"
DEFAULT_FIRST = """{greeting}

I came across {business_name} and wanted to introduce myself. I'm the {sender_title} of {company_name}, {company_description}.

{personal_line}

We're a small, hands-on team that works closely with businesses to understand their challenges and build tailored solutions that deliver real value. I'd be keen to explore whether we could support {business_name}.

Would you be open to a short call in the next week or two?

Best regards,
{sender_name}
{sender_title}, {company_name}"""
DEFAULT_FOLLOW1 = """{greeting}

Just following up on my note last week. If there are any repetitive admin, reporting or customer communication tasks taking up your team's time at {business_name}, I'd be happy to share a few quick ideas - no obligation.

Would a 15-minute call suit you sometime next week?

Best regards,
{sender_name}
{sender_title}, {company_name}"""
DEFAULT_FOLLOW2 = """{greeting}

I don't want to fill your inbox, so this will be my last note. If this ever becomes a priority for {business_name}, just reply to this email and I'll be glad to help.

All the best,
{sender_name}
{sender_title}, {company_name}"""
DEFAULT_LINE_PATTERN = ("Given <Business>'s work in <their specific field>, I believe there could be opportunities "
                        "to add value through AI automation of <3-5 repetitive tasks typical for that field>.")


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    email_verified = db.Column(db.Boolean, default=False, nullable=False)
    failed_logins = db.Column(db.Integer, default=0, nullable=False)
    locked_until = db.Column(db.DateTime)
    accepted_terms_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)
    session_version = db.Column(db.Integer, default=1, nullable=False)  # bump to log out all sessions

    # profile
    sender_name = db.Column(db.String(120), default="")
    sender_title = db.Column(db.String(120), default="")
    company_name = db.Column(db.String(160), default="")
    company_description = db.Column(db.String(400), default="")

    # connections (secrets are encrypted)
    gmail_address = db.Column(db.String(255), default="")
    gmail_app_password_enc = db.Column(db.Text, default="")
    gmail_verified_at = db.Column(db.DateTime)
    gemini_key_enc = db.Column(db.Text, default="")
    gemini_model = db.Column(db.String(80), default="gemini-flash-latest")

    # email content
    tpl_subject = db.Column(db.String(300), default=DEFAULT_SUBJECT)
    tpl_first = db.Column(db.Text, default=DEFAULT_FIRST)
    tpl_follow1 = db.Column(db.Text, default=DEFAULT_FOLLOW1)
    tpl_follow2 = db.Column(db.Text, default=DEFAULT_FOLLOW2)
    line_pattern = db.Column(db.Text, default=DEFAULT_LINE_PATTERN)
    line_example = db.Column(db.Text, default="")

    # sending rules
    daily_limit = db.Column(db.Integer, default=10)
    min_delay = db.Column(db.Integer, default=45)
    max_delay = db.Column(db.Integer, default=120)
    followup_after_days = db.Column(db.Integer, default=4)
    max_followups = db.Column(db.Integer, default=2)

    # automation
    auto_run = db.Column(db.Boolean, default=False)
    auto_hour = db.Column(db.Integer, default=10)  # UTC hour
    last_auto_run = db.Column(db.Date)

    # google sheet
    sheet_url = db.Column(db.String(500), default="")
    sheet_token = db.Column(db.String(120), default="")

    def get_id(self):
        # includes a version so that "log out everywhere" and password changes end old sessions
        return f"{self.id}:{self.session_version}"


class Lead(db.Model):
    __table_args__ = (db.UniqueConstraint("user_id", "source_id", name="uq_lead_source"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(255), nullable=False)
    keyword = db.Column(db.String(120), default="")
    city = db.Column(db.String(120), default="")
    country = db.Column(db.String(80), default="")
    website = db.Column(db.String(500), default="")
    email = db.Column(db.String(255), index=True)
    phone = db.Column(db.String(80), default="")
    address = db.Column(db.String(300), default="")
    contact_name = db.Column(db.String(120), default="")
    source = db.Column(db.String(40), default="openstreetmap")
    source_id = db.Column(db.String(200))
    status = db.Column(db.String(30), default="new", index=True)
    subject = db.Column(db.String(300))
    message_id = db.Column(db.String(300))
    followups = db.Column(db.Integer, default=0)
    first_sent_at = db.Column(db.DateTime)
    last_contact_at = db.Column(db.DateTime)
    followup1_at = db.Column(db.DateTime)
    followup2_at = db.Column(db.DateTime)
    website_summary = db.Column(db.Text, default="")
    personal_line = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=utcnow)


class Suppression(db.Model):
    __table_args__ = (db.UniqueConstraint("user_id", "email", name="uq_supp"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    email = db.Column(db.String(255), nullable=False)
    reason = db.Column(db.String(40), default="manual")
    created_at = db.Column(db.DateTime, default=utcnow)


class Job(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = db.Column(db.String(30), nullable=False)     # find | send | followup | sync
    params = db.Column(db.Text, default="{}")
    status = db.Column(db.String(20), default="queued", index=True)  # queued | running | done | failed | cancelled
    summary = db.Column(db.String(300), default="")
    log = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=utcnow)
    started_at = db.Column(db.DateTime)
    finished_at = db.Column(db.DateTime)


STATUS_LABELS = {
    "new": "Ready to send", "no_email": "No email found", "sent": "Emailed", "replied": "Replied",
    "bounced": "Bounced", "unsubscribed": "Unsubscribed", "done": "No response", "skipped": "Skipped",
    "in_sheet": "Already in sheet",
}


class SendEvent(db.Model):
    """One row per email actually sent - used for daily limits and the dashboard."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("lead.id", ondelete="SET NULL"))
    kind = db.Column(db.String(20), default="first")  # first | followup1 | followup2
    created_at = db.Column(db.DateTime, default=utcnow, index=True)
