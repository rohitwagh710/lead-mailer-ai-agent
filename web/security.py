"""Encryption of stored secrets, signed tokens for email links, and platform emails (verify / reset)."""
import base64
import hashlib
import smtplib
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer


# ---------------------------------------------------------------- encryption of users' secrets
def _fernet():
    key = current_app.config["ENCRYPTION_KEY"]
    # accept any string: derive a valid 32-byte Fernet key from it
    raw = hashlib.sha256(key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt(value):
    return _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt(token):
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return ""  # key changed: the user must enter the secret again


# ---------------------------------------------------------------- signed links
def _serializer(purpose):
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=purpose)


def make_token(purpose, data):
    return _serializer(purpose).dumps(data)


def read_token(purpose, token, max_age):
    try:
        return _serializer(purpose).loads(token, max_age=max_age)
    except (SignatureExpired, BadSignature):
        return None


# ---------------------------------------------------------------- passwords
def password_problem(pw, email=""):
    if len(pw) < 10:
        return "Use at least 10 characters."
    if pw.lower() in (email or "").lower() or pw.lower() in ("password123", "1234567890", "qwertyuiop"):
        return "Choose a less obvious password."
    if pw.isdigit() or pw.isalpha():
        return "Mix letters with numbers or symbols."
    return None


# ---------------------------------------------------------------- platform email
def mail_configured():
    c = current_app.config
    return bool(c.get("MAIL_SERVER") and c.get("MAIL_USERNAME") and c.get("MAIL_PASSWORD"))


def send_platform_mail(to, subject, body):
    """Send account emails (verification, password reset). Returns True if sent.
    Without MAIL_* settings (local development) the message is printed to the server log instead."""
    c = current_app.config
    if not mail_configured():
        current_app.logger.warning("MAIL not configured. Email to %s:\n%s\n%s", to, subject, body)
        return False
    msg = MIMEText(body, "plain", "utf-8")
    sender = c.get("MAIL_FROM") or c["MAIL_USERNAME"]
    msg["From"] = formataddr((c.get("APP_NAME", "Lead Mailer"), sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    with smtplib.SMTP_SSL(c["MAIL_SERVER"], int(c.get("MAIL_PORT", 465)), timeout=30) as s:
        s.login(c["MAIL_USERNAME"], c["MAIL_PASSWORD"])
        s.sendmail(sender, [to], msg.as_string())
    return True
