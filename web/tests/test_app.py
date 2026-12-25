"""End-to-end tests with Gmail, OpenStreetMap and Google AI mocked.   Run:  python -m unittest discover tests"""
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
TMP = tempfile.mkdtemp()
os.environ.update(DEV_MODE="1", RUN_WORKER="0", CREATE_APP="0",
                  DATABASE_URL="sqlite:///" + os.path.join(TMP, "test.db"),
                  SECRET_KEY="test-secret", ENCRYPTION_KEY="test-enc")

import app as webapp  # noqa: E402
import engine  # noqa: E402
import worker  # noqa: E402
from models import Lead, SendEvent, Suppression, User, db  # noqa: E402

APP = webapp.create_app(start_worker=False)

ELEMENTS = [
    {"type": "node", "id": 1, "tags": {"name": "The Olive Tree", "amenity": "restaurant",
                                       "website": "https://olivetree.example"}},
    {"type": "node", "id": 2, "tags": {"name": "No Mail Cafe", "amenity": "restaurant"}},
    {"type": "node", "id": 3, "tags": {"name": "Racks", "email": "bookings@racks.example"}},
]


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, pw):
        if pw != "abcdefghijklmnop":
            import smtplib
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    def sendmail(self, frm, to, msg):
        FakeSMTP.sent.append((frm, to, msg))

    def quit(self):
        pass


class FakeIMAP:
    def __init__(self, *a):
        pass

    def login(self, *a):
        pass

    def select(self, *a, **k):
        pass

    def search(self, _, query):
        if "bookings@racks.example" in query:
            return "OK", [b"7"]
        return "OK", [b""]

    def fetch(self, mid, what):
        return "OK", [(b"x", b"Subject: Re: hello\r\n\r\nThanks, please call me next week.")]

    def logout(self):
        pass


def token_of(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


class Flow(unittest.TestCase):
    def setUp(self):
        FakeSMTP.sent = []
        self.c = APP.test_client()

    def post(self, path, data, follow=True):
        page = self.c.get(path if not path.startswith("/leads/") or path.count("/") < 3 else "/leads")
        html = page.get_data(as_text=True)
        if 'name="csrf_token"' not in html:
            html = self.c.get("/dashboard").get_data(as_text=True)
        data = {**data, "csrf_token": token_of(html)}
        return self.c.post(path, data=data, follow_redirects=follow)

    def signup(self, email, pw="Correct-horse-9"):
        html = self.c.get("/signup").get_data(as_text=True)
        r = self.c.post("/signup", data={"email": email, "password": pw, "password2": pw, "terms": "1",
                                         "csrf_token": token_of(html)}, follow_redirects=True)
        return r

    def run_jobs(self):
        while worker.run_once(APP):
            pass

    # ------------------------------------------------------------------
    def test_full_flow(self):
        # CSRF is enforced
        self.assertEqual(self.c.post("/signup", data={"email": "x@y.com"}).status_code, 400)

        # sign up -> verification page with dev link
        r = self.signup("raj@vishverse.example")
        html = r.get_data(as_text=True)
        self.assertIn("Confirm your email address", html)
        link = re.search(r'href="(http://localhost/verify/[^"]+)"', html).group(1)

        # weak password rejected, duplicate rejected
        c2 = APP.test_client()
        h = c2.get("/signup").get_data(as_text=True)
        r2 = c2.post("/signup", data={"email": "weak@x.com", "password": "short", "password2": "short", "terms": "1",
                                      "csrf_token": token_of(h)})
        self.assertEqual(r2.status_code, 400)

        # send is blocked before verification
        self.assertIn("Confirm your email address first", self.c.get("/send").get_data(as_text=True))
        self.c.get(link.replace("http://localhost", ""), follow_redirects=True)
        with APP.app_context():
            self.assertTrue(User.query.filter_by(email="raj@vishverse.example").one().email_verified)

        # profile
        self.post("/settings/profile", {"sender_name": "Raj", "sender_title": "Tech Lead", "company_name": "Vishverse AI",
                                        "company_description": "a UK-based AI solutions company"})
        # gmail: wrong password, then right one; secret stored encrypted
        with mock.patch("engine.smtplib.SMTP_SSL", FakeSMTP):
            r = self.post("/settings/gmail", {"gmail_address": "raj@gmail.com", "gmail_app_password": "zzzz zzzz zzzz zzzz"})
            self.assertIn("did not accept", r.get_data(as_text=True))
            r = self.post("/settings/gmail", {"gmail_address": "raj@gmail.com", "gmail_app_password": "abcd efgh ijkl mnop"})
            self.assertIn("Connected", r.get_data(as_text=True))
        with APP.app_context():
            u = User.query.filter_by(email="raj@vishverse.example").one()
            self.assertNotIn("abcdefghijklmnop", u.gmail_app_password_enc)
            self.assertTrue(u.gmail_verified_at)

        # template validation
        r = self.post("/settings/email", {"tpl_subject": "Hi {business}", "tpl_first": "x", "tpl_follow1": "", "tpl_follow2": ""})
        self.assertIn("Unknown placeholder", r.get_data(as_text=True))

        # find (mocked map + websites)
        with mock.patch.object(engine.cli, "geocode", return_value=((51.4, -2.7, 51.5, -2.5), "City of Bristol, England, United Kingdom")), \
                mock.patch.object(engine.cli, "overpass", return_value=ELEMENTS), \
                mock.patch.object(engine.cli, "find_email_on_website",
                                  return_value=("hello@olivetree.example", "The Olive Tree | Mediterranean restaurant in Clifton")):
            r = self.post("/find", {"location": "Bristol, UK", "keyword": "restaurant", "max": "10"})
            self.assertIn("/activity/", r.request.path)
            self.run_jobs()
        with APP.app_context():
            leads = Lead.query.order_by(Lead.id).all()
            self.assertEqual([(l.name, l.status) for l in leads],
                             [("The Olive Tree", "new"), ("No Mail Cafe", "no_email"), ("Racks", "new")])
            self.assertEqual(leads[0].country, "UK")
            olive_id = leads[0].id
        page = self.c.get("/leads").get_data(as_text=True)
        self.assertIn("The Olive Tree", page)

        # preview contains greeting, company and opt-out
        detail = self.c.get(f"/leads/{olive_id}").get_data(as_text=True)
        self.assertIn("Hi The Olive Tree team,", detail)
        self.assertIn("Vishverse AI", detail)
        self.assertIn("unsubscribe", detail)

        # send (AI mocked) - needs the confirm box
        r = self.post("/send", {"limit": "5"})
        self.assertIn("Tick the box", r.get_data(as_text=True))
        with mock.patch("engine.smtplib.SMTP_SSL", FakeSMTP), mock.patch("engine.time.sleep"), \
                mock.patch("engine.random.randint", return_value=0), \
                mock.patch.object(engine.cli, "ai_complete",
                                  return_value="Given The Olive Tree's work in Mediterranean dining, I believe there could be opportunities to add value through automation of bookings and enquiries."):
            with APP.app_context():
                db.session.query(User).update({"gemini_key_enc": engine.encrypt("k") if False else ""})
            self.post("/send", {"limit": "5", "confirm": "1"})
            self.run_jobs()
        self.assertEqual(len(FakeSMTP.sent), 2)
        self.assertIn("Subject: AI automation for The Olive Tree", FakeSMTP.sent[0][2])
        self.assertIn("List-Unsubscribe", FakeSMTP.sent[0][2])
        with APP.app_context():
            self.assertEqual(SendEvent.query.count(), 2)
            self.assertEqual(Lead.query.filter_by(status="sent").count(), 2)

        # daily limit respected
        with APP.app_context():
            u = User.query.filter_by(email="raj@vishverse.example").one()
            u.daily_limit = 2
            db.session.add(Lead(user_id=u.id, name="Extra", email="extra@x.example", status="new"))
            db.session.commit()
        with mock.patch("engine.smtplib.SMTP_SSL", FakeSMTP):
            self.post("/send", {"limit": "5", "confirm": "1"})
            self.run_jobs()
        self.assertEqual(len(FakeSMTP.sent), 2)

        # follow-up: Racks replied, Olive Tree gets follow-up 1 (made due)
        with APP.app_context():
            u = User.query.filter_by(email="raj@vishverse.example").one()
            u.daily_limit = 10
            from datetime import timedelta
            for l in Lead.query.filter_by(status="sent"):
                l.last_contact_at = l.last_contact_at - timedelta(days=5)
            db.session.commit()
        with mock.patch("engine.smtplib.SMTP_SSL", FakeSMTP), mock.patch("engine.imaplib.IMAP4_SSL", FakeIMAP), \
                mock.patch("engine.time.sleep"), mock.patch("engine.random.randint", return_value=0):
            self.post("/followup", {})
            self.run_jobs()
        with APP.app_context():
            self.assertEqual(Lead.query.filter_by(name="Racks").one().status, "replied")
            olive = Lead.query.filter_by(name="The Olive Tree").one()
            self.assertEqual(olive.followups, 1)
        self.assertEqual(len(FakeSMTP.sent), 3)
        self.assertIn("Subject: Re: AI automation for The Olive Tree", FakeSMTP.sent[2][2])
        self.assertIn("In-Reply-To", FakeSMTP.sent[2][2])

        # sheet sync payload
        self.post("/settings/sheet", {"sheet_url": "https://script.google.com/macros/s/AKfyTEST/exec"})
        fake = mock.Mock()
        fake.json.return_value = {"ok": True, "added": 3, "updated": 0}
        with mock.patch("engine.requests.post", return_value=fake) as p:
            self.post("/sync", {})
            self.run_jobs()
            rows = p.call_args.kwargs["json"]["rows"]
            self.assertEqual({r["Company Name"] for r in rows}, {"The Olive Tree", "Racks", "Extra"})
            self.assertTrue(p.call_args.kwargs["json"]["token"].startswith("lm-"))

        # isolation: a second user cannot see or touch the first user's data
        other = APP.test_client()
        h = other.get("/signup").get_data(as_text=True)
        other.post("/signup", data={"email": "other@x.example", "password": "Another-pass-7", "password2": "Another-pass-7",
                                    "terms": "1", "csrf_token": token_of(h)})
        self.assertEqual(other.get(f"/leads/{olive_id}").status_code, 404)
        self.assertNotIn("The Olive Tree", other.get("/leads").get_data(as_text=True))
        self.assertNotIn("The Olive Tree", other.get("/leads/export").get_data(as_text=True))
        h = other.get("/leads").get_data(as_text=True)
        other.post("/leads/bulk", data={"ids": str(olive_id), "action": "delete", "csrf_token": token_of(h)})
        with APP.app_context():
            self.assertIsNotNone(db.session.get(Lead, olive_id))

        # logout, wrong passwords lock the account
        self.post("/logout", {})
        self.assertEqual(self.c.get("/dashboard").status_code, 302)
        for _ in range(5):
            h = self.c.get("/login").get_data(as_text=True)
            self.c.post("/login", data={"email": "raj@vishverse.example", "password": "wrong-pass-1", "csrf_token": token_of(h)})
        h = self.c.get("/login").get_data(as_text=True)
        r = self.c.post("/login", data={"email": "raj@vishverse.example", "password": "Correct-horse-9", "csrf_token": token_of(h)})
        self.assertEqual(r.status_code, 429)

        # password reset unlocks and logs in with the new password; link works only once
        h = self.c.get("/forgot").get_data(as_text=True)
        r = self.c.post("/forgot", data={"email": "raj@vishverse.example", "csrf_token": token_of(h)}, follow_redirects=True)
        reset_link = re.search(r"(/reset/[\w.\-]+)", r.get_data(as_text=True)).group(1)
        h = self.c.get(reset_link).get_data(as_text=True)
        self.c.post(reset_link, data={"password": "Brand-new-pass-3", "password2": "Brand-new-pass-3", "csrf_token": token_of(h)})
        self.assertEqual(self.c.get(reset_link).status_code, 400)
        h = self.c.get("/login").get_data(as_text=True)
        r = self.c.post("/login", data={"email": "raj@vishverse.example", "password": "Brand-new-pass-3", "csrf_token": token_of(h)})
        self.assertEqual(r.headers["Location"], "/dashboard")

        # open redirect is blocked
        self.post("/logout", {})
        h = self.c.get("/login").get_data(as_text=True)
        r = self.c.post("/login?next=https://evil.example", data={"email": "raj@vishverse.example",
                        "password": "Brand-new-pass-3", "csrf_token": token_of(h)})
        self.assertEqual(r.headers["Location"], "/dashboard")

        # every page renders while logged in
        for path in ["/dashboard", "/find", "/leads", "/leads/import", "/send", "/activity", "/help"] + \
                [f"/settings/{s}" for s in ("profile", "gmail", "ai", "email", "sending", "sheet", "contacts", "account")]:
            self.assertEqual(self.c.get(path).status_code, 200, path)

        # delete account removes everything
        self.post("/settings/account", {"action": "delete", "current_password": "Brand-new-pass-3", "confirm_text": "DELETE"})
        with APP.app_context():
            self.assertIsNone(User.query.filter_by(email="raj@vishverse.example").first())
            self.assertEqual(Lead.query.filter(Lead.name == "The Olive Tree").count(), 0)
            self.assertEqual(Suppression.query.count(), 0)


class SheetCheck(unittest.TestCase):
    """Before sending, companies the user's Google Sheet shows as already contacted are skipped."""

    def setUp(self):
        FakeSMTP.sent = []
        with APP.app_context():
            from datetime import datetime
            u = User(email="sheet@x.example", password_hash="x", email_verified=True, sender_name="Raj",
                     company_name="Vishverse AI", gmail_address="raj@gmail.com",
                     gmail_app_password_enc=__import__("security").encrypt("abcdefghijklmnop"), gmail_verified_at=datetime.now(),
                     sheet_url="https://script.google.com/macros/s/AKfyX/exec", sheet_token="lm-test")
            db.session.add(u)
            db.session.commit()
            self.uid = u.id
            for name, mail, site in [("Done By Hand", "info@byhand.example", ""),
                                     ("Same Website", "hello@samesite.example", "https://www.samesite.example/home"),
                                     ("Ready In Sheet", "hi@ready.example", ""),
                                     ("Brand New", "new@brandnew.example", "")]:
                db.session.add(Lead(user_id=u.id, name=name, email=mail, website=site, status="new"))
            db.session.commit()

    def tearDown(self):
        with APP.app_context():
            Lead.query.filter_by(user_id=self.uid).delete()
            SendEvent.query.filter_by(user_id=self.uid).delete()
            db.session.delete(db.session.get(User, self.uid))
            db.session.commit()

    def send(self, sheet_reply):
        from models import Job
        with APP.app_context():
            worker.queue_job(self.uid, "send", {"limit": 10})
        posted = mock.Mock()
        posted.json.return_value = {"ok": True, "added": 0, "updated": 0}
        with mock.patch("engine.smtplib.SMTP_SSL", FakeSMTP), mock.patch("engine.time.sleep"), \
                mock.patch("engine.random.randint", return_value=0), \
                mock.patch("engine.requests.get", side_effect=sheet_reply) as get, \
                mock.patch("engine.requests.post", return_value=posted) as post:
            while worker.run_once(APP):
                pass
        with APP.app_context():
            statuses = {l.name: l.status for l in Lead.query.filter_by(user_id=self.uid)}
            log = Job.query.filter_by(user_id=self.uid).order_by(Job.id.desc()).first().log
        return statuses, get, post, log

    def test_skips_contacted_companies(self):
        reply = mock.Mock()
        reply.json.return_value = {"ok": True, "rows": [
            {"email": "INFO@byhand.example", "website": "", "status": "Email Sent"},
            {"email": "", "website": "samesite.example", "status": "Meeting Booked"},
            {"email": "hi@ready.example", "website": "", "status": "Ready for Outreach"}]}
        statuses, get, post, log = self.send(lambda *a, **k: reply)
        self.assertEqual(statuses, {"Done By Hand": "in_sheet", "Same Website": "in_sheet",
                                    "Ready In Sheet": "sent", "Brand New": "sent"})
        self.assertEqual(get.call_args.kwargs["params"], {"token": "lm-test"})
        self.assertEqual(sorted(t[1][0] for t in FakeSMTP.sent), ["hi@ready.example", "new@brandnew.example"])
        self.assertIn("already contacted according to your Google Sheet", log)
        synced = {r["Company Name"] for r in post.call_args.kwargs["json"]["rows"]}
        self.assertEqual(synced, {"Ready In Sheet", "Brand New"})  # sheet keeps its own status for the others

    def test_sheet_unreachable_still_sends(self):
        import requests
        statuses, _, _, log = self.send(requests.ConnectionError("down"))
        self.assertEqual(set(statuses.values()), {"sent"})
        self.assertIn("Continuing without the sheet check", log)


class FriendlyErrors(unittest.TestCase):
    def test_connection_error_is_readable(self):
        import requests
        from worker import friendly_error
        req = requests.Request("GET", "https://nominatim.openstreetmap.org/search").prepare()
        msg = friendly_error(requests.exceptions.ConnectionError("Max retries exceeded ProxyError", request=req))
        self.assertIn("Could not connect to nominatim.openstreetmap.org", msg)
        self.assertNotIn("ProxyError", msg)
        self.assertIn("too long", friendly_error(requests.exceptions.ReadTimeout()))
        self.assertEqual(friendly_error(RuntimeError("Plain message")), "Plain message")


if __name__ == "__main__":
    unittest.main()
