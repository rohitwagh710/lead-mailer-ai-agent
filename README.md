# Lead Mailer: an AI agent for B2B outreach

An AI agent that runs a whole cold-outreach workflow: it **finds local businesses, finds their contact email, writes a personal line for each one with an LLM, sends the email from your Gmail, detects replies, and follows up**. It also keeps a Google Sheet tracker up to date.

It comes in two forms:

1. **Command-line agent** (`agent.py`): a single Python file, used for real outreach.
2. **Multi-user web app** (`web/`): a public website, sign-up, login, settings, background jobs and a clean UI, so anyone can use the same agent in the browser.

Total running cost: **₹0 / $0**. It uses OpenStreetMap, the free Gemini API tier, Gmail and Google Apps Script.

![Website](docs/screenshots/home.png)

**1-minute demo video (with voice and English subtitles):** [watch lead-mailer-demo.mp4](https://github.com/rohitwagh710/lead-mailer-ai-agent/blob/main/docs/demo/lead-mailer-demo.mp4)

[![Lead Mailer demo video](docs/demo/poster.jpg)](https://github.com/rohitwagh710/lead-mailer-ai-agent/blob/main/docs/demo/lead-mailer-demo.mp4)

The full story of how I built it, with the problems I hit and the decisions I made, is in [docs/project-writeup.md](docs/project-writeup.md) ([PDF](docs/project-writeup.pdf)).

---

## The problem

Manual B2B outreach meant: search Google Maps for "restaurants in Bristol", open each website, hunt for an email, copy a template, rewrite one line for that business, send, then remember to follow up four days later and update a spreadsheet.

## What the agent does

```
location + keyword
      │
      ▼
 1. Geocode the area ............ Nominatim API (OpenStreetMap)
 2. Find businesses ............. Overpass API, 6 mirror servers + fallback search
 3. Find a contact email ........ scrape homepage + contact pages, regex, ranking, junk filter
 4. Remember everything ......... SQLite state machine, de-duplication, do-not-contact list
 5. Personalise ................. Gemini LLM writes one grounded sentence per business
 6. Send ........................ Gmail SMTP, daily cap, random human-like delays, opt-out line
 7. Read the inbox .............. Gmail IMAP: replies, bounces, "unsubscribe"
 8. Follow up ................... same thread (In-Reply-To), max 2, only if no reply
 9. Report ...................... Google Sheet via an Apps Script web-app webhook
```

Example of a personal line the AI wrote from a real company's website:

> *Given Managed Water's work in Legionella risk assessments, water hygiene monitoring and water treatment services, I believe there could be opportunities to add value through AI automation of compliance reporting, risk assessment documentation, routine client communications and inspection scheduling.*

## Where the AI is used

The LLM (Google Gemini) does one job: it reads the text of each business's own website and writes the one sentence that makes the email personal. Everything else (searching, finding emails, sending, reading the inbox, follow-ups, the sheet) is ordinary, deterministic Python. That split is deliberate: the steps that must be reliable and safe are code, and the AI is used only where language is needed. In other words, it is an **AI agent** that follows a fixed workflow: the AI writes, and the code decides the steps.

## Engineering decisions

| Problem | What I did |
|---|---|
| Free map servers are often busy (HTTP 406 / 429 / 504, or HTML instead of JSON) | Rotate through 6 Overpass mirrors, retry with backoff, and fall back to Nominatim search. Errors are made readable. |
| LLMs can invent facts | Prompt is **grounded** in text scraped from the business's own website, uses a few-shot example, and the output is rejected unless it names the business. A rule-based sentence is used if the AI fails. |
| LLM models get retired (404) or rate-limited (429) | Model fallback chain with retries. The API key goes in a header, never in the URL. |
| Wrong inboxes (privacy@, press@, careers@) | Blocklist of role inboxes, and ranking that prefers info@ / hello@ / bookings@ on the business's own domain. |
| Never email someone twice | SQLite statuses (new → sent → replied / bounced / unsubscribed / done), unique keys, a suppression table, and a check against the Google Sheet before sending. |
| Protecting the Gmail account | Daily limit, random 45-120 s delays, `List-Unsubscribe` header, dry-run mode. |
| Updating a sheet without a paid API | A Google Apps Script web app with a shared token. It upserts by email or website and never overwrites the user's own notes. |

## Web app (`web/`)

| | |
|---|---|
| ![Overview](docs/screenshots/dashboard.png) | ![Live task log](docs/screenshots/job.png) |
| ![Leads](docs/screenshots/leads.png) | ![Lead detail](docs/screenshots/lead.png) |
| ![Send](docs/screenshots/send.png) | ![Gmail settings](docs/screenshots/settings_gmail.png) |

**Features:** a public website with a product tour and a live example email, sign-up with email confirmation, login, password reset, a 7-step onboarding checklist, background search and send jobs with a live log, a leads table with filters, bulk actions and CSV import/export, a per-lead email preview with an editable AI line, settings (profile, Gmail, AI, templates, sending rules, Google Sheet, do-not-contact), and account data export and deletion.

**Security:**
- scrypt password hashing and strong-password rules; account lockout after 5 failures; per-IP rate limits
- signed, expiring, single-use reset links
- CSRF on every form; Secure / HttpOnly / SameSite cookies; strict Content-Security-Policy, HSTS and frame-blocking
- users' Gmail App Passwords and API keys **encrypted at rest** (Fernet)
- every query scoped to the logged-in user, which the tests check

**Design:** one typeface (Inter, self-hosted), one accent colour, soft greys and line icons. The type scale and spacing follow Google's Material 3 and Microsoft's Fluent 2 (16/24 body text, 24/32 to 56/64 headings, a 4px spacing grid). No inline scripts, so the strict CSP holds. It works on phones, tablets and desktops.

**Tests:** `web/tests/test_app.py` has an end-to-end test that covers sign-up → confirm → setup → find → send → daily limit → follow-up → sheet sync → isolation between users → lockout → reset → account deletion, with Gmail, maps and AI mocked. Further tests cover skipping companies already contacted in the Google Sheet, sending when the sheet is unreachable, and readable error messages.

## Tech stack

Python 3.12 · requests · SQLite / PostgreSQL · Flask · SQLAlchemy · Flask-Login · Flask-WTF · cryptography · Gunicorn · Docker · Caddy (automatic HTTPS) · Gemini API · OpenStreetMap (Nominatim, Overpass) · Gmail SMTP/IMAP · Google Apps Script · HTML, CSS and plain JavaScript

## Run it

**Command-line agent**
```bash
pip install -r requirements.txt
cp .env.example .env          # add your Gmail App Password, name, company, optional Gemini key
python agent.py find --location "Bristol, UK" --keyword restaurant --max 20
python agent.py send --dry-run    # preview, sends nothing
python agent.py send --limit 5
python agent.py followup          # run daily
```

**Web app**
```bash
git clone https://github.com/rohitwagh710/lead-mailer-ai-agent.git
cd lead-mailer-ai-agent/web
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
DEV_MODE=1 python app.py          # http://127.0.0.1:5000
DEV_MODE=1 python -m unittest discover tests
```
Deployment with Docker and HTTPS: see [web/README.md](web/README.md).

## Project structure

```
agent.py                 command-line agent (find, send, followup, sync, import, export, status)
templates/               email templates for the CLI
google_sheet_script.gs   Apps Script connector for the CLI
web/                     multi-user web app (Flask)
  app.py  engine.py  worker.py  models.py  security.py
  templates/  static/  tests/  Dockerfile  docker-compose.yml
docs/                    screenshots and a Marathi user guide
```

## Responsible use

The agent is built for B2B email to business addresses. Every email has an opt-out line, opt-outs and bounces are never contacted again, and sending is rate-limited. Follow the email-marketing law that applies to you (for example UK PECR / GDPR or US CAN-SPAM).

## What I learned

APIs and HTTP (status codes, headers, retries, rate limits), JSON, web scraping and regex, SQLite and state machines, prompt engineering and grounding to reduce hallucination, SMTP and IMAP, webhooks, authentication and web security, background jobs, testing with mocks, and deployment with Docker.
