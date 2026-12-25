# Lead Mailer: how I built it

Source code: github.com/rohitwagh710/lead-mailer-ai-agent

## Why I built it

At work I send cold emails to small businesses: restaurants, hotels, clinics, manufacturers. Our company builds AI automation and custom software, and these businesses are the people who might need it.

Doing it by hand was slow. I would search Google Maps for "restaurants in Bristol", open each website, look for an email address, paste my template, rewrite one line so it mentioned that business, send it, and then try to remember to follow up four days later. Then I had to update a spreadsheet so I didn't email the same place twice.

Most of that is copying and pasting. Only one part needs real thought: the sentence that shows I actually looked at their business. So I wanted a tool that does the copying for me and uses AI only for that one sentence. I also wanted it to cost nothing.

## What it does

You give it a place and a type of business, for example "restaurant" in "Bristol, UK". It then:

1. finds the businesses on the map,
2. visits each website and looks for a contact email,
3. writes one sentence about that business using Google's Gemini model,
4. sends my email from my own Gmail, slowly, with a daily limit,
5. checks my inbox for replies, bounces and "unsubscribe" messages,
6. sends up to two follow-ups to people who haven't replied,
7. keeps a Google Sheet up to date with every company and its status.

It exists in two forms. The first is a single Python script, `agent.py`, that I run from the terminal. The second is a web app, so other people can sign up and use the same thing in a browser.

## How each step works

**Finding businesses.** I use OpenStreetMap because it is free and needs no API key. Nominatim turns "Bristol, UK" into a map area, and the Overpass API returns every restaurant inside it, with name, website, phone and address when people have added them. The public Overpass servers are often busy, so the agent tries six of them in turn and falls back to a simpler Nominatim search if they all fail.

**Finding an email.** The agent downloads the homepage and pages like /contact, then pulls out anything that looks like an email address with a regular expression. Not every address it finds is useful. My first real run picked up dataprotection@uwe.ac.uk for a restaurant on a university campus and sustainability@ for a steak chain. Now it ignores inboxes like privacy@, press@, careers@ and hr@, and prefers info@, hello@ and bookings@ on the business's own domain. In practice, three to five businesses in ten have an email on their website.

**The personal sentence.** This is the only part that uses AI. My email has one sentence that changes for each company, in this pattern: "Given [company]'s work in [their field], I believe there could be opportunities to add value through AI automation of [things they probably do by hand]." The agent sends Gemini the text from the company's website, my pattern, and one example I wrote myself. It tells the model to use only what is on the website. If the answer doesn't mention the company's name, or Gemini is down, the agent uses a plain sentence based on the business type instead. A bad sentence never stops the email.

**Sending.** Emails go out through Gmail's SMTP server using a Google App Password, so they come from my own address and appear in my Sent folder. I wait a random 45 to 120 seconds between emails and stop at a daily limit (I use 10 on a new account). Every email ends with a line explaining how to opt out. A dry-run mode prints every email without sending anything, which I use before each batch.

**Replies and follow-ups.** When I run the follow-up step, usually once a day, the agent reads my inbox over IMAP. A reply marks that company as replied and stops all follow-ups. A bounce or an "unsubscribe" adds the address to a do-not-contact list. Everyone else gets a follow-up after four days, sent in the same thread so it reads like a normal reminder.

**Remembering who got what.** A small SQLite database stores every business and its status: new, sent, replied, bounced, unsubscribed or finished. Before sending, the agent also reads my Google Sheet and skips any company the sheet already shows as contacted. That covers companies I emailed by hand before the tool existed.

**The Google Sheet.** Google's Sheets API needs a cloud project and credentials, which felt heavy for one sheet. Instead I wrote a short Google Apps Script that runs as a web app inside the sheet. The agent sends it rows with a secret token, and the script adds new companies or updates existing ones. It never overwrites the notes I type into the sheet myself.

## The web app

The web app is built with Flask. It uses the same search and email code as the script, plus what a public app needs:

- Accounts: sign-up with email confirmation, login, password reset, and an option to log out of every device.
- Each user's Gmail App Password and Gemini key are encrypted before they are saved.
- Searches and sending run as background jobs, with a live log on the page.
- A leads table with filters, search, bulk actions, and CSV import and export.
- A preview of each email before sending, where you can edit the personal sentence.
- Settings for the email text, sending limits, follow-ups and the Google Sheet.
- Users can download or delete all their data.

For security, passwords are hashed with scrypt, every form has a CSRF token, an account locks after five wrong passwords, and the browser is sent a strict Content Security Policy. Every database query is filtered by the logged-in user, and a test checks that one user cannot see another user's leads.

The design is plain on purpose: one font, one accent colour, light grey backgrounds and simple line icons. I based the text sizes and spacing on the design guidelines Google and Microsoft publish for their own products, and checked every page on a phone, a tablet and a laptop.

## Problems I ran into

Most of the work went into things that broke when the tool met the real internet.

- **The map servers refused my requests.** Three Overpass servers returned "406 Not Acceptable" because of a request header I was sending, and the others were overloaded. I removed the header, added more servers and the fallback search.
- **The AI model disappeared.** The Gemini model I started with was switched off for new users and began returning 404. The agent now tries a list of models in order and still works if one is retired.
- **A limit that blocked everything.** After sending four emails, I asked it to send four more and it said the daily limit was reached. My code was subtracting emails already sent from the number I asked for. I fixed the calculation and now print how many were sent today out of the limit.
- **Wrong inboxes.** This is the problem with the university and sustainability addresses described above.
- **Error messages nobody could read.** When the internet was down, the web app showed raw text like "HTTPSConnectionPool ... ProxyError". Now it says it could not connect to the map service and to try again in a few minutes.

## Decisions and why

- **Free tools only.** OpenStreetMap, Gmail, the free Gemini tier and Apps Script cover everything, so it costs nothing to run. Google Places would find more businesses, but it needs a credit card.
- **AI for one job only.** Searching, sending and follow-ups have to behave the same way every time, so they are ordinary code. The AI only writes, and its output is checked before it is used. It is an AI agent that follows a fixed workflow: the AI writes, the code decides the steps.
- **SQLite first.** One file, no server to install. The web app can switch to PostgreSQL by changing one setting.
- **Safety over speed.** Daily limits, delays, previews, a confirmation box and an opt-out line slow things down. They also protect the Gmail account and the people receiving the emails.

## Testing

The web app has automated tests that run the whole journey with fake Gmail, fake maps and a fake AI: sign up, confirm the email, set up, search, send, hit the daily limit, follow up, sync the sheet, lock an account, reset a password and delete the account. Other tests cover the Google Sheet check and the error messages. I also click through every page in a real browser to check that the buttons, forms and mobile menu work.

The script has been used for real. It found restaurants in Bristol, sent emails from my Gmail and updated my sheet. Real sending from the web app still needs to be tested on a live server, because my test machine can't reach Gmail.

## What I would do next

- Put the web app online on a server with its own domain.
- Add Google Places and Companies House as optional sources, so it finds more manufacturers and the names of company directors.
- Let the AI decide more of the workflow, for example which businesses look like a good fit, while keeping a person in charge of what gets sent.

## Tools used

Python, requests, Flask, SQLAlchemy, Flask-Login, Flask-WTF, SQLite and PostgreSQL, the cryptography library, Gunicorn, Docker, Caddy, the Gemini API, OpenStreetMap (Nominatim and Overpass), Gmail SMTP and IMAP, Google Apps Script, and HTML, CSS and plain JavaScript.
