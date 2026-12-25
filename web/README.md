# Lead Mailer: web app

A public, multi-user version of the lead-mailer agent. People sign up, connect their own Gmail, find businesses, preview personal emails, send them, and follow up, all in the browser.

## What's inside

| File | What it does |
|---|---|
| `app.py` | Web pages, sign-up, login, settings, all actions |
| `models.py` | Database tables (users, leads, jobs, do-not-contact list, send log) |
| `engine.py` | The agent's work for each user: search, write personal lines, send, check replies, follow up, Google Sheet |
| `worker.py` | Runs searches and sending in the background, plus the optional daily run |
| `security.py` | Encryption of saved passwords and keys, signed email links, account emails |
| `templates/`, `static/` | Public website and app pages, one font (Inter), one stylesheet, plain JavaScript |
| `sheet_script.gs` | Google Sheet connector, shown to each user with their own key |
| `tests/test_app.py` | Tests with Gmail, maps and AI mocked |

Search and website scraping are reused from `../agent.py`, so keep the `web` folder next to `agent.py`.

## Security built in

- Passwords stored as scrypt hashes. A strong password is required at sign-up.
- Email confirmation before sending. Password reset links expire after 1 hour and work only once.
- After 5 wrong passwords the account locks for 15 minutes. Sign-up, login and reset requests are rate limited per IP.
- CSRF protection on every form. Secure, HttpOnly, SameSite cookies. Strict Content Security Policy, HSTS and clickjacking protection.
- Gmail App Passwords and AI keys are encrypted at rest (Fernet).
- Every database query is filtered by the logged-in user, and this isolation is covered by the test.
- Changing your password or pressing "log out everywhere" ends all other sessions.
- Users can export or delete all their data.
- Sending safety: daily limit (platform maximum `MAX_DAILY_LIMIT`), random gaps between emails, a preview with a confirmation box, an opt-out line in every email, and a do-not-contact list that blocks replies with "unsubscribe" and bounced addresses.
- If a Google Sheet is connected, every send first reads it and skips companies the sheet shows as already contacted (status "Already in sheet"), including ones entered by hand.

## Run on your own computer (Mac)

```bash
git clone https://github.com/rohitwagh710/lead-mailer-ai-agent.git
cd lead-mailer-ai-agent/web
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
DEV_MODE=1 python app.py
```
Open http://127.0.0.1:5000. In DEV_MODE no mail server is needed: the confirmation link appears on the page.

Tests:
```bash
DEV_MODE=1 python -m unittest discover tests
```

## Put it live (recommended: one small server with Docker)

1. Get a Linux server: Oracle Cloud "Always Free" VM (free), or Hetzner / DigitalOcean (about 4-6 USD a month).
2. Point a domain at the server's IP (DNS A record), e.g. `leads.yourcompany.com`.
3. On the server, install Docker, copy the whole `lead-mailer-agent` folder there, then:
   ```bash
   cd lead-mailer-agent/web
   cp .env.example .env
   nano .env        # fill DOMAIN, SECRET_KEY, ENCRYPTION_KEY, MAIL_*
   docker compose up -d --build
   ```
4. Open `https://your-domain`. Caddy gets the HTTPS certificate automatically.

Backups: the database lives in the Docker volume `appdata`, as `/srv/web/data/app.db`. Copy it regularly. Keep `ENCRYPTION_KEY` safe: without it, saved Gmail App Passwords cannot be read.

Why not a free "sleeping" host? The app has a background worker that sends emails over minutes and runs daily follow-ups. Hosts that put free apps to sleep stop that worker, and some free hosts block outgoing email ports. A small always-on server avoids both problems.

## Before you open it to the public

- Fill in `CONTACT_EMAIL` and have the Terms and Privacy pages checked for your country.
- Use a dedicated mailbox for `MAIL_*` (account confirmation and reset emails).
- Keep `MAX_DAILY_LIMIT` low (50 or less) to protect users' Gmail accounts and your reputation.
- Google may limit or review apps whose users send a lot through Gmail. App Passwords work today. For larger scale, plan a move to "Sign in with Google" (OAuth) with Gmail API verification.
