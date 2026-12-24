#!/usr/bin/env python3
"""
Lead Mailer Agent - free (0 cost) cold-email agent.

  1. FIND   : location + keyword  -> businesses from OpenStreetMap (free, no API key)
  2. ENRICH : visit each business website -> find its contact email
  3. SEND   : personalise your template ({business_name}, {city}, ...) -> send from your Gmail
  4. FOLLOW : check inbox for replies / bounces / unsubscribes -> send follow-ups to the rest

Usage (see README.md):
  python agent.py find --location "Bristol, UK" --keyword restaurant
  python agent.py send --dry-run
  python agent.py send
  python agent.py followup
  python agent.py run --location "Bristol, UK" --keyword restaurant   (find + send)
  python agent.py status
  python agent.py export leads.csv
  python agent.py import my_list.csv --keyword restaurant --location Bristol
"""
import argparse
import csv
import datetime as dt
import email
import email.utils
import imaplib
import json
import os
import random
import re
import smtplib
import sqlite3
import sys
import time
from email.mime.text import MIMEText
from urllib.parse import urljoin, urlparse

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "leads.db")
UA = "LeadMailerAgent/1.1 (small B2B lead finder; python-requests)"
SITE_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS = [
    "https://overpass-api.de/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
    "https://z.overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

# keyword -> OpenStreetMap tags. Anything not listed falls back to a name search.
KEYWORD_TAGS = {
    "restaurant": ['"amenity"="restaurant"'],
    "restaurants": ['"amenity"="restaurant"'],
    "cafe": ['"amenity"="cafe"'],
    "bar": ['"amenity"="bar"'],
    "pub": ['"amenity"="pub"'],
    "fast food": ['"amenity"="fast_food"'],
    "hotel": ['"tourism"="hotel"'],
    "hotels": ['"tourism"="hotel"'],
    "guest house": ['"tourism"="guest_house"'],
    "motel": ['"tourism"="motel"'],
    "manufacturer": ['"man_made"="works"', '"industrial"', '"craft"', '"office"="company"'],
    "manufacturers": ['"man_made"="works"', '"industrial"', '"craft"', '"office"="company"'],
    "manufacturing": ['"man_made"="works"', '"industrial"', '"craft"'],
    "factory": ['"man_made"="works"', '"industrial"'],
    "warehouse": ['"building"="warehouse"', '"industrial"="warehouse"'],
    "bakery": ['"shop"="bakery"'],
    "gym": ['"leisure"="fitness_centre"'],
    "clinic": ['"amenity"="clinic"'],
    "dentist": ['"amenity"="dentist"'],
    "salon": ['"shop"="hairdresser"', '"shop"="beauty"'],
    "retail": ['"shop"'],
    "shop": ['"shop"'],
    "office": ['"office"'],
    "care home": ['"social_facility"="nursing_home"'],
    "school": ['"amenity"="school"'],
}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
BAD_EMAIL_PARTS = (
    "example.", "sentry", "wixpress", "domain.com", "email.com", "yourname", "@2x",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", "noreply", "no-reply",
    "u003e", "godaddy", "cloudflare", "schema.org", "w3.org",
)
# inboxes that never lead to a sale (legal, press, HR, IT...)
WRONG_INBOXES = {"dataprotection", "data.protection", "dpo", "gdpr", "privacy", "legal", "compliance",
                 "press", "media", "pr", "marketing.press", "sustainability", "careers", "jobs", "recruitment",
                 "hr", "abuse", "webmaster", "postmaster", "security", "complaints", "investors", "ir"}
GOOD_PREFIXES = ("info", "contact", "hello", "enquiries", "enquiry", "sales", "office",
                 "admin", "bookings", "reservations", "manager", "team")
CONTACT_WORDS = ("contact", "about", "enquir", "get-in-touch", "reach", "impressum")


# --------------------------------------------------------------------------- config
def load_config():
    cfg = {}
    path = os.path.join(HERE, ".env")
    if not os.path.exists(path):  # Windows-friendly alternative name
        path = os.path.join(HERE, "env.txt")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    for k in list(cfg):  # real environment variables win
        cfg[k] = os.environ.get(k, cfg[k])
    defaults = {
        "GMAIL_ADDRESS": "", "GMAIL_APP_PASSWORD": "", "SENDER_NAME": "", "COMPANY_NAME": "", "SENDER_TITLE": "",
        "DAILY_LIMIT": "40", "MIN_DELAY_SECONDS": "45", "MAX_DELAY_SECONDS": "120",
        "FOLLOWUP_AFTER_DAYS": "4", "MAX_FOLLOWUPS": "2",
        "TEMPLATE_FILE": "templates/first_email.txt",
        "FOLLOWUP_TEMPLATES": "templates/followup_1.txt,templates/followup_2.txt",
        "GEMINI_API_KEY": "", "GEMINI_MODEL": "gemini-flash-latest",
        "MAX_RESULTS": "60",
        "SHEET_WEBHOOK_URL": "", "SHEET_TOKEN": "", "SHEET_INCLUDE_NO_EMAIL": "no",
    }
    for k, v in defaults.items():
        cfg.setdefault(k, os.environ.get(k, v))
    return cfg


# --------------------------------------------------------------------------- database
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, keyword TEXT, city TEXT, website TEXT, email TEXT, phone TEXT,
            address TEXT, osm_id TEXT UNIQUE, source TEXT,
            status TEXT DEFAULT 'new',          -- new | no_email | sent | replied | bounced | unsubscribed | done
            subject TEXT, message_id TEXT, followups INTEGER DEFAULT 0,
            first_sent_at TEXT, last_contact_at TEXT, created_at TEXT, notes TEXT
        )""")
    cols = [r[1] for r in con.execute("PRAGMA table_info(leads)")]
    for col in ("contact_name", "country", "followup1_at", "followup2_at", "ai_line"):
        if col not in cols:
            con.execute(f"ALTER TABLE leads ADD COLUMN {col} TEXT")
    con.execute("CREATE TABLE IF NOT EXISTS suppression (email TEXT PRIMARY KEY, reason TEXT, at TEXT)")
    return con


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def is_suppressed(con, addr):
    return con.execute("SELECT 1 FROM suppression WHERE email=?", (addr.lower(),)).fetchone() is not None


def suppress(con, addr, reason):
    con.execute("INSERT OR REPLACE INTO suppression VALUES (?,?,?)", (addr.lower(), reason, now()))


# --------------------------------------------------------------------------- FIND
def geocode(location):
    r = requests.get(NOMINATIM, params={"q": location, "format": "json", "limit": 1},
                     headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    data = r.json()
    if not data:
        sys.exit(f"Location not found: {location}")
    s, n, w, e = map(float, data[0]["boundingbox"])
    return (s, w, n, e), data[0]["display_name"]


def build_overpass_query(keyword, bbox, limit):
    bb = ",".join(f"{x:.5f}" for x in bbox)
    tags = KEYWORD_TAGS.get(keyword.lower().strip())
    parts = []
    if tags:
        for t in tags:
            parts.append(f'nwr[{t}]["name"]({bb});')
    else:
        safe = re.sub(r'[^\w\s-]', '', keyword)
        parts.append(f'nwr["name"~"{safe}",i]({bb});')
        parts.append(f'nwr["description"~"{safe}",i]["name"]({bb});')
    return f'[out:json][timeout:120];({"".join(parts)});out tags center {limit * 4};'


def overpass(query):
    """Ask several free Overpass servers in turn; they are often busy, so retry with a pause."""
    problems = []
    for round_no in range(2):
        if round_no:
            print("    Waiting 20 seconds and trying again...")
            time.sleep(20)
        for url in OVERPASS:
            host = urlparse(url).netloc
            try:
                r = requests.post(url, data={"data": query}, timeout=150, headers={"User-Agent": UA})
            except requests.RequestException as ex:
                problems.append(f"{host}: {type(ex).__name__}")
                continue
            if r.ok:
                try:
                    return r.json().get("elements", [])
                except ValueError:
                    pass
            reason = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text)).strip()
            m = re.search(r"(Error|runtime|rate_limited|timeout|too busy).{0,140}", reason, re.I)
            reason = m.group(0) if m else reason[:140]
            problems.append(f"{host}: HTTP {r.status_code} {reason}")
            print(f"    {host} busy/failed (HTTP {r.status_code}), trying next server...")
    print("    Overpass servers unavailable:\n      " + "\n      ".join(problems[-len(OVERPASS):]))
    return None


def nominatim_search(keyword, location, bbox, limit):
    """Backup search using OpenStreetMap's Nominatim (max 1 request/second, as its policy asks)."""
    s, w, n, e = bbox
    results, exclude = [], []
    queries = [({"q": keyword, "viewbox": f"{w},{n},{e},{s}", "bounded": 1}),
               ({"q": f"{keyword} in {location}"})]
    for base in queries:
        while len(results) < limit:
            params = {**base, "format": "jsonv2", "limit": 40, "extratags": 1, "addressdetails": 1}
            if exclude:
                params["exclude_place_ids"] = ",".join(exclude)
            try:
                r = requests.get(NOMINATIM, params=params, headers={"User-Agent": UA}, timeout=40)
                r.raise_for_status()
                batch = r.json()
            except Exception as ex:
                print(f"    Nominatim error: {ex}")
                break
            time.sleep(1.2)
            new = [x for x in batch if str(x.get("place_id")) not in exclude]
            if not new:
                break
            for x in new:
                exclude.append(str(x.get("place_id")))
                if not x.get("name"):
                    continue
                a = x.get("address") or {}
                tags = dict(x.get("extratags") or {})
                tags.update({"name": x["name"], "addr:housenumber": a.get("house_number", ""),
                             "addr:street": a.get("road", ""), "addr:postcode": a.get("postcode", "")})
                results.append({"type": x.get("osm_type", "node"), "id": x.get("osm_id"), "tags": tags})
            if len(batch) < 40:
                break
        if len(results) >= limit:
            break
    return results


def clean_email(addr):
    addr = addr.strip().strip(".,;:").lower()
    if addr.startswith("mailto:"):
        addr = addr[7:]
    addr = addr.split("?")[0]
    if not EMAIL_RE.fullmatch(addr) or any(b in addr for b in BAD_EMAIL_PARTS):
        return None
    if addr.split("@")[0] in WRONG_INBOXES:  # not a sales/owner inbox -> skip
        return None
    return addr


def pick_best_email(emails, website):
    emails = list(dict.fromkeys(e for e in (clean_email(x) for x in emails) if e))
    if not emails:
        return None
    domain = urlparse(website or "").netloc.lower().removeprefix("www.")

    def score(e):
        s = 0
        if domain and domain in e.split("@")[1]:
            s += 10
        if e.split("@")[0] in GOOD_PREFIXES:
            s += 5
        if e.split("@")[1] in ("gmail.com", "hotmail.com", "outlook.com", "yahoo.com", "yahoo.co.uk"):
            s += 1
        return s
    return sorted(emails, key=score, reverse=True)[0]


def extract_emails(html):
    found = set(re.findall(r'mailto:([^"\'>\s]+)', html, re.I))
    text = html.replace(" [at] ", "@").replace(" (at) ", "@").replace("[at]", "@").replace("(at)", "@").replace(" [dot] ", ".").replace("&#64;", "@")
    found.update(EMAIL_RE.findall(text))
    return found


def find_email_on_website(website):
    if not website:
        return None, ""
    if not website.startswith("http"):
        website = "http://" + website
    seen, emails, snippet = set(), set(), ""
    queue = [website]
    for guess in ("/contact", "/contact-us", "/about"):
        queue.append(urljoin(website, guess))
    pages = 0
    while queue and pages < 5:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            r = requests.get(url, headers={"User-Agent": SITE_UA}, timeout=15)
            if r.status_code >= 400 or "text/html" not in r.headers.get("content-type", "text/html"):
                continue
        except Exception:
            continue
        pages += 1
        html = r.text
        if not snippet:
            title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
            desc = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', html, re.I)
            body = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer)[^>]*>.*?</\1>", " ", html)
            body = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()
            snippet = " | ".join([x.group(1).strip() for x in (title, desc) if x] + [body[:900]])[:1200]
        emails |= extract_emails(html)
        if pages == 1:  # discover real contact links from the homepage
            for href in re.findall(r'href=["\']([^"\'#]+)', html, re.I):
                if any(w in href.lower() for w in CONTACT_WORDS):
                    full = urljoin(r.url, href)
                    if urlparse(full).netloc == urlparse(r.url).netloc:
                        queue.insert(0, full)
        if pick_best_email(emails, website):
            break
    return pick_best_email(emails, website), snippet


def cmd_find(args, cfg):
    con = db()
    limit = args.max or int(cfg["MAX_RESULTS"])
    print(f"[find] Locating '{args.location}' ...")
    bbox, display = geocode(args.location)
    city = args.location.split(",")[0].strip()
    country = args.location.split(",")[-1].strip() if "," in args.location else display.split(",")[-1].strip()
    if country.lower() in ("united kingdom", "england", "scotland", "wales", "great britain", "gb"):
        country = "UK"
    print(f"[find] Area: {display}")
    print(f"[find] Searching OpenStreetMap for '{args.keyword}' ...")
    elements = overpass(build_overpass_query(args.keyword, bbox, limit))
    if elements is None:
        print("[find] Using backup search (Nominatim)...")
        elements = nominatim_search(args.keyword, args.location, bbox, limit * 3)
    if not elements:
        sys.exit("[find] Nothing found right now. OpenStreetMap servers may be busy - try again in 10 minutes.")
    print(f"[find] {len(elements)} places found. Looking for emails (this takes a while)...")
    added = with_email = 0
    for el in elements:
        if added >= limit:
            break
        t = el.get("tags", {})
        name = t.get("name")
        osm_id = f'{el["type"]}/{el["id"]}'
        if not name or con.execute("SELECT 1 FROM leads WHERE osm_id=?", (osm_id,)).fetchone():
            continue
        website = t.get("website") or t.get("contact:website") or t.get("url") or ""
        mail = clean_email(t.get("email") or t.get("contact:email") or "")
        snippet = ""
        if website:
            site_mail, snippet = find_email_on_website(website)
            mail = mail or site_mail
        if mail and con.execute("SELECT 1 FROM leads WHERE email=?", (mail,)).fetchone():
            continue
        addr = ", ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street"),
                                     t.get("addr:postcode")) if x)
        status = "new" if mail else "no_email"
        con.execute("""INSERT INTO leads (name,keyword,city,website,email,phone,address,osm_id,source,
                       status,created_at,notes,country) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (name, args.keyword, city, website, mail, t.get("phone") or t.get("contact:phone"),
                     addr, osm_id, "openstreetmap", status, now(), snippet, country))
        con.commit()
        added += 1
        with_email += bool(mail)
        print(f"  {'✔' if mail else '·'} {name[:45]:45} {mail or '(no email found)'}")
        time.sleep(0.5)
    print(f"\n[find] Saved {added} businesses, {with_email} with an email. "
          f"Next: python agent.py send --dry-run")
    sheet_sync(con, cfg)


def cmd_import(args, cfg):
    """Import your own CSV. Columns: name, email, website, city, phone, contact_name, about
    (only name + email or website are required; contact_name gives "Hi Keith,")."""
    con = db()
    n = 0
    with open(args.file, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            name, website = row.get("name"), row.get("website", "")
            mail = clean_email(row.get("email", ""))
            if not name:
                continue
            snippet = row.get("about", "")
            if website:
                site_mail, site_snippet = find_email_on_website(website)
                mail, snippet = mail or site_mail, snippet or site_snippet
            if mail and con.execute("SELECT 1 FROM leads WHERE email=?", (mail,)).fetchone():
                continue
            contact = row.get("contact_name") or row.get("first_name") or row.get("contact") or ""
            con.execute("""INSERT OR IGNORE INTO leads (name,keyword,city,website,email,phone,osm_id,source,
                           status,created_at,notes,contact_name) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (name, args.keyword or row.get("keyword", ""), args.location or row.get("city", ""),
                         website, mail, row.get("phone"), f"csv/{name}/{mail or website}", "csv",
                         "new" if mail else "no_email", now(), snippet, contact.split(" ")[0]))
            n += 1
    con.commit()
    print(f"[import] {n} rows imported.")


# --------------------------------------------------------------------------- personalise
def read_template(path):
    full = path if os.path.isabs(path) else os.path.join(HERE, path)
    with open(full, encoding="utf-8") as f:
        raw = f.read().strip()
    subject = ""
    if raw.lower().startswith("subject:"):
        first, _, raw = raw.partition("\n")
        subject = first.split(":", 1)[1].strip()
    return subject, raw.strip()


class SafeDict(dict):
    def __missing__(self, key):
        return ""


# Used when there is no Gemini key (or the AI call fails): what each sector struggles with.
DOMAIN_FALLBACK = {
    "restaurant": "hospitality and food service", "cafe": "hospitality and food service",
    "pub": "hospitality", "bar": "hospitality", "hotel": "hospitality and guest services",
    "manufacturer": "manufacturing", "manufacturing": "manufacturing", "factory": "manufacturing",
    "warehouse": "logistics and warehousing", "clinic": "healthcare", "dentist": "dental care",
    "care home": "care services", "salon": "health and beauty", "gym": "fitness",
}
DOMAIN_TASKS = {
    "hospitality and food service": "staff rotas, bookings, supplier orders, customer enquiries and reviews",
    "hospitality": "staff rotas, bookings, supplier orders and customer enquiries",
    "hospitality and guest services": "reservations, guest communication, housekeeping schedules and reporting",
    "manufacturing": "order processing, quoting, production reporting, quality documentation and supplier communication",
    "logistics and warehousing": "order tracking, stock reporting, scheduling and customer updates",
    "healthcare": "appointment booking, patient communication, documentation and admin",
    "dental care": "appointment reminders, patient communication and practice admin",
    "care services": "care documentation, staff scheduling, compliance reporting and family communication",
}


def ai_complete(cfg, prompt):
    key = cfg.get("GEMINI_API_KEY")
    if not key:
        return ""
    models = [cfg["GEMINI_MODEL"]] + [m for m in ("gemini-flash-latest", "gemini-flash-lite-latest",
                                                   "gemini-3.5-flash-lite") if m != cfg["GEMINI_MODEL"]]
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.6}}
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            try:
                r = requests.post(url, headers={"x-goog-api-key": key}, json=body, timeout=90)
            except requests.RequestException:
                continue  # timeout: retry, then next model
            if r.status_code in (429, 500, 503):  # busy / rate limit: wait, retry, then next model
                time.sleep(15 * (attempt + 1)); continue
            if r.status_code == 404:  # model retired -> next model
                break
            if not r.ok:
                print(f"    (AI skipped: Gemini error {r.status_code} - check GEMINI_API_KEY)")
                return ""
            try:
                return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip().strip('"')
            except (KeyError, IndexError, ValueError):
                break
    print("    (AI skipped: Gemini unavailable right now, using standard sentence)")
    return ""


def domain_line(cfg, lead):
    """The sentence that changes for every client, e.g.
    "Given Managed Water's work in water safety and Legionella risk management, I believe there could be
     opportunities to add value through AI automation of ... ." """
    prompt = f"""You help write a B2B cold email from {cfg['COMPANY_NAME']}, a UK AI solutions company
(AI automation and Generative AI). Write exactly ONE sentence for the email body, in this pattern:

"Given <Business>'s work in <their specific field>, I believe there could be opportunities to add value through AI automation of <3-5 repetitive tasks typical for THAT field>."

Example for a water-safety company:
"Given Managed Water's work in water safety and Legionella risk management, I believe there could be opportunities to add value through AI automation of repetitive administrative tasks, client communication, documentation, reporting and other day-to-day business processes."

Rules: describe their field accurately from the info below; tasks must be realistic for that industry;
British English; no exaggeration, no invented facts, no quotes, no emojis; output only the sentence.

Business name: {lead['name']}
Category: {lead['keyword'] or 'unknown'}
City: {lead['city'] or 'unknown'}
From their website: {lead['notes'] or 'n/a'}"""
    text = ai_complete(cfg, prompt)
    text = text.split("\n")[0].strip() if text else ""
    if text and lead["name"].split()[0].lower() in text.lower():
        return text
    kw = (lead["keyword"] or "").lower().strip()
    field = DOMAIN_FALLBACK.get(kw, kw)
    if not field:
        return (f"Given the work {lead['name']} does, I believe there could be opportunities to add value "
                f"through AI automation of repetitive administrative tasks, client communication, "
                f"documentation, reporting and other day-to-day business processes.")
    tasks = DOMAIN_TASKS.get(field, "repetitive administrative tasks, client communication, documentation, "
                                    "reporting and other day-to-day business processes")
    return (f"Given {lead['name']}'s work in {field}, I believe there could be opportunities to add value "
            f"through AI automation of {tasks}.")


def render(template_path, cfg, lead, ai=True):
    subject, body = read_template(template_path)
    values = SafeDict(
        business_name=lead["name"], city=lead["city"] or "", keyword=lead["keyword"] or "",
        website=lead["website"] or "", sender_name=cfg["SENDER_NAME"],
        company_name=cfg["COMPANY_NAME"], sender_title=cfg["SENDER_TITLE"],
        contact_name=lead["contact_name"] or "",
        greeting=f"Hi {lead['contact_name']}," if lead["contact_name"] else f"Hi {lead['name']} team,",
    )
    if ai and "{domain_line}" in body:
        values["domain_line"] = domain_line(cfg, lead)
    body = body.format_map(values)
    body = re.sub(r"\n{3,}", "\n\n", body)
    body += ("\n\n--\nIf you'd rather not hear from us, just reply with \"unsubscribe\" "
             "and we won't email you again.")
    render.last_domain_line = values.get("domain_line", "")
    return subject.format_map(values), body


# --------------------------------------------------------------------------- SEND
class Mailer:
    def __init__(self, cfg, dry_run):
        self.cfg, self.dry, self.smtp = cfg, dry_run, None
        if not dry_run:
            if not cfg["GMAIL_ADDRESS"] or not cfg["GMAIL_APP_PASSWORD"]:
                sys.exit("Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env (see README).")
            self.smtp = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60)
            self.smtp.login(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"].replace(" ", ""))

    def send(self, to, subject, body, reply_to_id=None):
        msg = MIMEText(body, "plain", "utf-8")
        frm = self.cfg["GMAIL_ADDRESS"] or "you@example.com"
        msg["From"] = email.utils.formataddr((self.cfg["SENDER_NAME"], frm))
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid(domain=frm.split("@")[-1])
        msg["List-Unsubscribe"] = f"<mailto:{frm}?subject=unsubscribe>"
        if reply_to_id:
            msg["In-Reply-To"] = reply_to_id
            msg["References"] = reply_to_id
        if self.dry:
            print("-" * 70 + f"\nTO: {to}\nSUBJECT: {subject}\n\n{body}\n" + "-" * 70)
        else:
            self.smtp.sendmail(frm, [to], msg.as_string())
        return msg["Message-ID"]

    def pause(self):
        if not self.dry:
            s = random.randint(int(self.cfg["MIN_DELAY_SECONDS"]), int(self.cfg["MAX_DELAY_SECONDS"]))
            print(f"    waiting {s}s (looks human, avoids spam filters)...")
            time.sleep(s)

    def close(self):
        if self.smtp:
            self.smtp.quit()


def sent_today(con):
    today = dt.date.today().isoformat()
    return con.execute("SELECT COUNT(*) FROM leads WHERE substr(last_contact_at,1,10)=?",
                       (today,)).fetchone()[0]


def cmd_send(args, cfg):
    con = db()
    left_today = int(cfg["DAILY_LIMIT"]) - (0 if args.dry_run else sent_today(con))
    if left_today <= 0:
        print(f"[send] Daily safety limit of {cfg['DAILY_LIMIT']} emails reached (DAILY_LIMIT in env.txt). "
              "Run again tomorrow.")
        return
    budget = min(args.limit, left_today) if args.limit else left_today
    if not args.dry_run:
        print(f"[send] Sent today: {sent_today(con)} / {cfg['DAILY_LIMIT']}. Sending up to {budget} now.")
    q = "SELECT * FROM leads WHERE status='new' AND email IS NOT NULL"
    params = []
    if args.keyword:
        q += " AND keyword=?"; params.append(args.keyword)
    rows = con.execute(q + " ORDER BY id LIMIT ?", (*params, budget)).fetchall()
    if not rows:
        print("[send] No new leads with email. Run 'find' first.")
        return
    contacted = sheet_already_contacted(cfg)
    fresh = []
    for lead in rows:
        if key_email(lead["email"]) in contacted or key_site(lead["website"]) in contacted:
            print(f"[send] Skipping {lead['name']} - already contacted in your Google Sheet.")
            con.execute("UPDATE leads SET status='in_sheet' WHERE id=?", (lead["id"],))
        else:
            fresh.append(lead)
    con.commit()
    rows = fresh
    if not rows:
        print("[send] Nothing new to send.")
        return
    mailer = Mailer(cfg, args.dry_run)
    print(f"[send] {'DRY RUN - nothing is sent. ' if args.dry_run else ''}{len(rows)} emails to go.")
    try:
        for i, lead in enumerate(rows, 1):
            if is_suppressed(con, lead["email"]):
                con.execute("UPDATE leads SET status='unsubscribed' WHERE id=?", (lead["id"],))
                continue
            subject, body = render(cfg["TEMPLATE_FILE"], cfg, lead)
            print(f"[{i}/{len(rows)}] -> {lead['name']} <{lead['email']}>")
            try:
                mid = mailer.send(lead["email"], subject, body)
            except smtplib.SMTPRecipientsRefused:
                con.execute("UPDATE leads SET status='bounced' WHERE id=?", (lead["id"],))
                con.commit()
                continue
            if not args.dry_run:
                con.execute("""UPDATE leads SET status='sent', subject=?, message_id=?, first_sent_at=?,
                               last_contact_at=?, ai_line=? WHERE id=?""",
                            (subject, mid, now(), now(), getattr(render, "last_domain_line", ""), lead["id"]))
                con.commit()
                if i < len(rows):
                    mailer.pause()
    finally:
        mailer.close()
    print("[send] Done.")
    if not args.dry_run:
        sheet_sync(con, cfg)


# --------------------------------------------------------------------------- inbox check + FOLLOW-UP
def check_inbox(con, cfg):
    """Mark leads who replied / bounced / unsubscribed, so they never get a follow-up."""
    print("[inbox] Checking Gmail for replies, bounces and unsubscribes...")
    M = imaplib.IMAP4_SSL("imap.gmail.com")
    M.login(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"].replace(" ", ""))
    M.select("INBOX", readonly=True)
    since = (dt.date.today() - dt.timedelta(days=60)).strftime("%d-%b-%Y")
    leads = {r["email"]: r for r in con.execute("SELECT * FROM leads WHERE status='sent'")}
    replied = bounced = unsub = 0
    for addr, lead in leads.items():
        typ, data = M.search(None, f'(FROM "{addr}" SINCE {since})')
        ids = data[0].split() if typ == "OK" else []
        if not ids:
            continue
        is_unsub = False
        for mid in ids[-3:]:
            _, msg_data = M.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT)] BODY.PEEK[TEXT]<0.500>)")
            blob = b" ".join(p[1] for p in msg_data if isinstance(p, tuple)).decode("utf-8", "ignore").lower()
            if "unsubscribe" in blob or "remove me" in blob or "stop emailing" in blob:
                is_unsub = True
        if is_unsub:
            suppress(con, addr, "unsubscribe")
            con.execute("UPDATE leads SET status='unsubscribed' WHERE id=?", (lead["id"],)); unsub += 1
        else:
            con.execute("UPDATE leads SET status='replied' WHERE id=?", (lead["id"],)); replied += 1
    # bounces
    typ, data = M.search(None, f'(OR FROM "mailer-daemon" FROM "postmaster" SINCE {since})')
    for mid in (data[0].split() if typ == "OK" else []):
        _, msg_data = M.fetch(mid, "(BODY.PEEK[TEXT]<0.4000>)")
        text = b" ".join(p[1] for p in msg_data if isinstance(p, tuple)).decode("utf-8", "ignore").lower()
        for addr in leads:
            if addr in text:
                suppress(con, addr, "bounce")
                con.execute("UPDATE leads SET status='bounced' WHERE email=? AND status='sent'", (addr,))
                bounced += 1
    con.commit()
    M.logout()
    print(f"[inbox] replied: {replied}, bounced: {bounced}, unsubscribed: {unsub}")


def cmd_followup(args, cfg):
    con = db()
    if not args.dry_run:
        check_inbox(con, cfg)
    templates = [t.strip() for t in cfg["FOLLOWUP_TEMPLATES"].split(",") if t.strip()]
    max_f = min(int(cfg["MAX_FOLLOWUPS"]), len(templates))
    cutoff = (dt.datetime.now() - dt.timedelta(days=int(cfg["FOLLOWUP_AFTER_DAYS"]))).isoformat()
    rows = con.execute("SELECT * FROM leads WHERE status='sent' AND followups<? AND last_contact_at<=?",
                       (max_f, cutoff)).fetchall()
    budget = int(cfg["DAILY_LIMIT"]) - (0 if args.dry_run else sent_today(con))
    rows = rows[:max(budget, 0)]
    # leads that already got every follow-up and never answered -> done
    con.execute("UPDATE leads SET status='done' WHERE status='sent' AND followups>=? AND last_contact_at<=?",
                (max_f, cutoff))
    con.commit()
    if not rows:
        print("[followup] Nobody needs a follow-up today.")
        if not args.dry_run:
            sheet_sync(con, cfg)  # still push replied / bounced status changes
        return
    mailer = Mailer(cfg, args.dry_run)
    print(f"[followup] {len(rows)} follow-ups to send.")
    try:
        for i, lead in enumerate(rows, 1):
            _, body = render(templates[lead["followups"]], cfg, lead, ai=False)
            subject = lead["subject"] or ""
            subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
            print(f"[{i}/{len(rows)}] follow-up #{lead['followups'] + 1} -> {lead['name']} <{lead['email']}>")
            mailer.send(lead["email"], subject, body, reply_to_id=lead["message_id"])
            if not args.dry_run:
                col = "followup1_at" if lead["followups"] == 0 else "followup2_at"
                con.execute(f"UPDATE leads SET followups=followups+1, last_contact_at=?, {col}=? WHERE id=?",
                            (now(), now(), lead["id"]))
                con.commit()
                if i < len(rows):
                    mailer.pause()
    finally:
        mailer.close()
    print("[followup] Done.")
    if not args.dry_run:
        sheet_sync(con, cfg)


# --------------------------------------------------------------------------- GOOGLE SHEET
STATUS_LABELS = {
    "new": "Ready for Outreach", "no_email": "Email Not Found", "sent": "Email Sent",
    "replied": "Replied", "bounced": "Email Bounced", "unsubscribed": "Unsubscribed",
    "done": "No Response",
}


def key_email(addr):
    addr = (addr or "").strip().lower()
    return "e:" + addr if "@" in addr else None


def key_site(url):
    url = (url or "").strip().lower()
    url = re.sub(r"^https?://", "", url).removeprefix("www.").split("/")[0]
    return "w:" + url if "." in url else None


def sheet_date(iso):
    return dt.datetime.fromisoformat(iso).strftime("%d-%b-%Y") if iso else ""


def lead_to_row(lead):
    status = STATUS_LABELS.get(lead["status"], "")
    if lead["status"] == "sent" and lead["followups"]:
        status = f"Follow-up {lead['followups']} Sent"
    site = re.sub(r"^https?://", "", lead["website"] or "").removeprefix("www.").rstrip("/")
    phone = (lead["phone"] or "").split(";")[0].strip().lstrip("+")
    remarks = "Found and emailed by AI agent."
    if lead["ai_line"]:
        remarks += " " + lead["ai_line"]
    elif lead["status"] == "no_email":
        remarks = "Found by AI agent. No email on website - try phone/LinkedIn."
    return {
        "Company Name": lead["name"], "Website Link": site,
        "Contact Person": lead["contact_name"] or "Not Found", "Designation": "Not Identified",
        "Industry": (lead["keyword"] or "").title(), "Email": lead["email"] or "Not Available",
        "Phone": phone, "LinkedIn Profile": "Research Required",
        "Lead Source": "AI Agent (" + ("OpenStreetMap" if lead["source"] == "openstreetmap" else "CSV") + ")",
        "Country": lead["country"] or "", "Date Contacted": sheet_date(lead["first_sent_at"]),
        "Follow-up 1": sheet_date(lead["followup1_at"]), "Follow-up 2": sheet_date(lead["followup2_at"]),
        "Status": status, "Meeting Scheduled": "No", "Proposal Sent": "No",
        "Expected Deal Value": "TBD", "Remarks": remarks,
    }


def sheet_call(cfg, method, payload=None):
    url = cfg.get("SHEET_WEBHOOK_URL")
    if not url:
        return None
    if method == "GET":
        r = requests.get(url, params={"token": cfg["SHEET_TOKEN"]}, timeout=60)
    else:
        r = requests.post(url, json={"token": cfg["SHEET_TOKEN"], **payload}, timeout=120)
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("Sheet script did not answer with JSON - check the deployment (Who has access: Anyone)")
    if not data.get("ok"):
        raise RuntimeError(data.get("error", "unknown error"))
    return data


def sheet_already_contacted(cfg):
    """Emails/websites in your sheet that were contacted (by you or the agent) - never email them again."""
    try:
        data = sheet_call(cfg, "GET")
    except Exception as ex:
        print(f"[sheet] Could not read Google Sheet ({ex}) - continuing without it.")
        return set()
    if not data:
        return set()
    keys = set()
    for row in data.get("rows", []):
        status = (row.get("status") or "").strip().lower()
        if status in ("", "ready for outreach", "email not found"):
            continue
        for k in (key_email(row.get("email")), key_site(row.get("website"))):
            if k:
                keys.add(k)
    return keys


def sheet_sync(con, cfg, quiet=False):
    if not cfg.get("SHEET_WEBHOOK_URL"):
        return
    q = "SELECT * FROM leads WHERE status!='in_sheet'"
    if cfg.get("SHEET_INCLUDE_NO_EMAIL", "no").lower() not in ("yes", "true", "1"):
        q += " AND email IS NOT NULL"
    rows = [lead_to_row(l) for l in con.execute(q + " ORDER BY id")]
    if not rows:
        return
    try:
        res = sheet_call(cfg, "POST", {"rows": rows})
        print(f"[sheet] Google Sheet updated: {res.get('added', 0)} new rows, {res.get('updated', 0)} rows updated.")
    except Exception as ex:
        print(f"[sheet] Could not update Google Sheet: {ex}")


def cmd_sync(args, cfg):
    if not cfg.get("SHEET_WEBHOOK_URL"):
        sys.exit("Set SHEET_WEBHOOK_URL and SHEET_TOKEN in env.txt first (see README).")
    sheet_sync(db(), cfg)


# --------------------------------------------------------------------------- misc
def cmd_status(args, cfg):
    con = db()
    print("Status counts:")
    for r in con.execute("SELECT status, COUNT(*) c FROM leads GROUP BY status ORDER BY c DESC"):
        print(f"  {r['status']:14} {r['c']}")
    print(f"Sent today: {sent_today(con)} / {cfg['DAILY_LIMIT']}")


def cmd_export(args, cfg):
    con = db()
    rows = con.execute("SELECT * FROM leads ORDER BY id").fetchall()
    with open(args.file, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if rows:
            w.writerow(rows[0].keys())
        w.writerows([tuple(r) for r in rows])
    print(f"[export] {len(rows)} leads -> {args.file}")


def cmd_unsubscribe(args, cfg):
    con = db()
    suppress(con, args.email, "manual")
    con.execute("UPDATE leads SET status='unsubscribed' WHERE email=?", (args.email.lower(),))
    con.commit()
    print(f"{args.email} will never be emailed again.")


def main():
    cfg = load_config()
    p = argparse.ArgumentParser(description="Free AI cold-email agent")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("find", help="find businesses + emails")
    f.add_argument("--location", "-l", required=True)
    f.add_argument("--keyword", "-k", required=True)
    f.add_argument("--max", type=int)

    s = sub.add_parser("send", help="send first email to new leads")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--limit", type=int)
    s.add_argument("--keyword")

    fu = sub.add_parser("followup", help="check replies + send follow-ups")
    fu.add_argument("--dry-run", action="store_true")

    r = sub.add_parser("run", help="find + send in one go")
    r.add_argument("--location", "-l", required=True)
    r.add_argument("--keyword", "-k", required=True)
    r.add_argument("--max", type=int)
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--limit", type=int)

    sub.add_parser("status")
    sub.add_parser("sync", help="push all leads to your Google Sheet")
    e = sub.add_parser("export"); e.add_argument("file")
    i = sub.add_parser("import"); i.add_argument("file")
    i.add_argument("--keyword", default=""); i.add_argument("--location", default="")
    u = sub.add_parser("unsubscribe"); u.add_argument("email")

    a = p.parse_args()
    if a.cmd == "run":
        cmd_find(a, cfg)
        cmd_send(a, cfg)
    else:
        {"find": cmd_find, "send": cmd_send, "followup": cmd_followup, "status": cmd_status,
         "export": cmd_export, "import": cmd_import, "unsubscribe": cmd_unsubscribe, "sync": cmd_sync}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
