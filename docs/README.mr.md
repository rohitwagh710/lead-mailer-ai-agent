# Lead Mailer Agent – मोफत AI ईमेल एजंट

तुम्ही फक्त **लोकेशन** आणि **कीवर्ड** द्या. एजंट त्या भागातले बिझनेस शोधतो, त्यांचा ईमेल शोधतो,
तुमच्या टेम्पलेटमध्ये त्यांचे नाव घालून तुमच्या Gmail मधून मेल पाठवतो. नंतर रिप्लाय आला का ते तपासतो
आणि ज्यांनी रिप्लाय दिला नाही त्यांना फॉलो-अप पाठवतो. **खर्च: ₹0.**

## स्ट्रॅटेजी (हे कसं काम करतं)

| पायरी | काय होतं | मोफत टूल |
|---|---|---|
| 1. शोधणे | "Bristol, UK" + "restaurant" → त्या भागातली सगळी रेस्टॉरंट्स | OpenStreetMap (Nominatim + Overpass API), API key लागत नाही |
| 2. ईमेल शोधणे | प्रत्येक बिझनेसची वेबसाइट, Contact आणि About पेजेस उघडून ईमेल शोधतो (info@, contact@ यांना प्राधान्य) | Python `requests` |
| 3. पर्सनलाइझ | नाव भरतो. AI त्यांची वेबसाइट वाचून त्यांच्या क्षेत्राप्रमाणे वाक्य (`{domain_line}`) लिहितो | Google Gemini free tier (हवं असल्यास) |
| 4. पाठवणे | तुमच्या Gmail मधून, प्रत्येक मेलमध्ये 45–120 सेकंदांचा गॅप, दिवसाला 40 ची मर्यादा | Gmail SMTP + App Password |
| 5. फॉलो-अप | Inbox तपासून रिप्लाय, बाउन्स आणि unsubscribe शोधतो, ते सोडून इतरांना 4 दिवसांनी फॉलो-अप (एकाच थ्रेडमध्ये, "Re:") | Gmail IMAP |
| 6. रेकॉर्ड | प्रत्येक लीडची स्थिती (new / sent / replied / bounced …) सेव्ह होते, कोणालाही दोनदा पहिला मेल जात नाही | SQLite (`leads.db`) |

## सेटअप (एकदाच, अंदाजे 10 मिनिटे)

1. **Python 3.10+ इन्स्टॉल करा:** https://www.python.org/downloads/ (Windows वर इन्स्टॉल करताना "Add Python to PATH" ✔ करा)
2. हा फोल्डर उघडून टर्मिनल/CMD मध्ये चालवा:
   ```
   pip install -r requirements.txt
   ```
3. **Gmail App Password बनवा:**
   - https://myaccount.google.com/security वर **2-Step Verification** चालू करा
   - https://myaccount.google.com/apppasswords वर जाऊन "Mail agent" नावाचा पासवर्ड बनवा (16 अक्षरे मिळतील)
4. `env.txt` उघडून त्यात तुमचा App Password भरा. बाकी माहिती आधीच भरलेली आहे.
5. (हवं असल्यास) https://aistudio.google.com/apikey वरून मोफत Gemini key घेऊन `.env` मध्ये `GEMINI_API_KEY=` मध्ये टाका.
6. `templates/first_email.txt` मध्ये तुमचा मेल आधीच टाकलेला आहे. पहिली ओळ `Subject: ...` अशी असली पाहिजे.

## प्रत्येक क्लायंटसाठी मेल कसा बदलतो

| Placeholder | काय भरलं जातं |
|---|---|
| `{greeting}` | नाव माहीत असेल तर `Hi Keith,`, नाहीतर `Hi Managed Water team,` |
| `{business_name}` | कंपनीचं नाव |
| `{domain_line}` | **दर वेळी नवीन लिहिलं जाणारं वाक्य.** AI क्लायंटची वेबसाइट वाचून त्यांचं क्षेत्र ओळखतो आणि त्या क्षेत्रातली कामं लिहितो. उदा. *"Given Managed Water's work in water safety and Legionella risk management, I believe there could be opportunities to add value through AI automation of risk assessment reports, client communication and compliance documentation."* |
| `{sender_name}` `{sender_title}` `{company_name}` | Raj, Tech Lead, Vishverse AI (env.txt मधून) |
| `{city}` `{keyword}` `{website}` `{contact_name}` | इतर माहिती |

**`{domain_line}` नीट बनण्यासाठी Gemini key नक्की घ्या** (मोफत आहे): https://aistudio.google.com/apikey → `env.txt` मध्ये `GEMINI_API_KEY=` नंतर टाका.
Key नसेल तर एजंट keyword वरून ठरलेलं साधं वाक्य वापरतो (restaurant → staff rotas, bookings…; manufacturer → order processing, quoting…), पण ते AI इतकं अचूक नसतं.

**व्यक्तीचं नाव ("Hi Keith,") हवं असेल तर** CSV बनवून import करा:
```
name,email,website,contact_name
Managed Water,keith@managedwater.co.uk,https://managedwater.co.uk,Keith
```
`python agent.py import list.csv --location Bristol`

## रोज वापरायचे कमांड्स

```
# 1) बिझनेस + ईमेल शोधा
python agent.py find --location "Bristol, UK" --keyword restaurant
python agent.py find --location "Bristol, UK" --keyword hotel
python agent.py find --location "Bristol, UK" --keyword manufacturer

# 2) आधी फक्त बघा, काय पाठवलं जाईल (काहीही पाठवत नाही)
python agent.py send --dry-run

# 3) खरंच पाठवा
python agent.py send

# 4) रोज एकदा: रिप्लाय तपासा + फॉलो-अप पाठवा
python agent.py followup

# इतर
python agent.py status                    # किती sent / replied / bounced
python agent.py export leads.csv          # Excel मध्ये उघडण्यासाठी
python agent.py import my_list.csv --keyword restaurant --location Bristol   # तुमची स्वतःची यादी (name,email,website)
python agent.py unsubscribe someone@x.com # एखाद्याला कायमचं वगळा
```

Windows वर `run_daily.bat` वर डबल-क्लिक केलं तर `followup` आणि `send` दोन्ही चालतात.
ते **Task Scheduler** मध्ये रोज सकाळी 10 वाजता चालेल असं सेट करा (Create Basic Task → Daily → Start a program → `run_daily.bat`).

## महत्त्वाचे नियम (अकाउंट ब्लॉक होऊ नये आणि कायद्याचं पालन व्हावं)

- **दिवसाला 30–50 मेलच पाठवा.** नवीन Gmail असेल तर पहिला आठवडा 15–20 ने सुरुवात करा. Gmail ची कमाल मर्यादा 500/दिवस आहे, पण जास्त पाठवल्यास spam म्हणून ब्लॉक होण्याचा धोका असतो.
- शक्य असेल तर **कंपनीचा Google Workspace ईमेल** वापरा (उदा. rohit@yourcompany.com). त्यावर विश्वास जास्त बसतो आणि मर्यादाही 2000/दिवस आहे.
- **UK (Bristol) साठी कायदा (PECR / UK GDPR):** कंपन्यांच्या (Ltd, LLP) सामान्य ईमेलवर (info@, contact@) B2B मार्केटिंग मेल पाठवता येतो, पण
  1. तुम्ही कोण आहात ते स्पष्ट लिहा,
  2. प्रत्येक मेलमध्ये unsubscribe चा पर्याय द्या (एजंट तो आपोआप जोडतो),
  3. unsubscribe म्हणणाऱ्यांना पुन्हा मेल करू नका (एजंट त्यांना आपोआप वगळतो).
  **Sole trader किंवा partnership** (एका व्यक्तीचा व्यवसाय) यांना कायद्याने "व्यक्ती" मानलं जातं, आणि त्यांच्या परवानगीशिवाय मार्केटिंग मेल पाठवणे नियमबाह्य आहे. शंका असल्यास कंपनीच्या कायदेशीर टीमला विचारा.
- टेम्पलेट छोटा ठेवा. लिंक आणि अटॅचमेंट कमी ठेवा, आणि "FREE!!!" सारखे शब्द टाळा.

## मर्यादा (प्रामाणिकपणे)

- OpenStreetMap मध्ये सगळेच बिझनेस नसतात. UK मध्ये रेस्टॉरंट आणि हॉटेल्स चांगल्या प्रमाणात मिळतात, पण मॅन्युफॅक्चरर्स कमी मिळतात.
  त्यांच्यासाठी Google Maps किंवा Companies House मधून यादी CSV मध्ये घ्या आणि `import` कमांड वापरा. एजंट त्यांच्या वेबसाइटवरून ईमेल शोधून देईल.
- सगळ्या वेबसाइटवर ईमेल दिलेला नसतो (काही फक्त contact form वापरतात). अशा लीड्स `no_email` स्थितीत राहतात.
  त्यांचा फोन नंबर `export` केलेल्या CSV मध्ये मिळतो.
- Google Maps मधून आपोआप डेटा काढणे (scraping) हे Google च्या नियमांविरुद्ध आहे, म्हणून हा एजंट ते करत नाही.

## Google Sheet (Client Acquisition Tracker) आपोआप अपडेट करणे

एजंट प्रत्येक `find`, `send` आणि `followup` नंतर तुमची Google Sheet अपडेट करतो:
- **नवीन कंपनी** → पुढचा Lead ID (H013, H014…) देऊन नवीन ओळ जोडतो. त्यात Company, Website, Industry, Email, Phone, Country, Date Contacted, Status आणि Remarks (AI वाक्य) भरलं जातं.
- **आधीपासून असलेली कंपनी** (Email किंवा Website जुळली तर) → फक्त Status, Date Contacted, Follow-up 1/2 आणि रिकामे किंवा "Not Found" सेल अपडेट होतात.
- **तुम्ही हाताने लिहिलेलं** (Remarks, Meeting Scheduled, Proposal Sent, Deal Value, "Meeting Booked" सारखा Status, लिंक्स) **कधीही बदललं जात नाही.**
- Sheet मध्ये ज्यांना आधीच मेल गेला आहे (Status = Email Sent वगैरे), त्यांना एजंट **पुन्हा मेल पाठवत नाही.**

Status ची नावं: Ready for Outreach → Email Sent → Follow-up 1 Sent → Follow-up 2 Sent → Replied / Email Bounced / Unsubscribed / No Response

### सेटअप (5 मिनिटे, एकदाच)
1. Google Sheet उघडा → **Extensions → Apps Script**.
2. तिथला सगळा कोड काढून `google_sheet_script.gs` मधला संपूर्ण कोड पेस्ट करा → **Save** (💾).
   (तुमच्या टॅबचं नाव `Sheet1` नसेल तर `SHEET_NAME` बदला.)
3. **Deploy → New deployment** → ⚙️ → **Web app** निवडा.
   - Execute as: **Me**
   - Who has access: **Anyone**
   → **Deploy** → Google परवानगी विचारेल: *Authorize access* → तुमचं अकाउंट → *Advanced* → *Go to … (unsafe)* → *Allow*.
   (हा तुमचाच स्क्रिप्ट आहे, म्हणून Google "unverified" दाखवतो. ते नॉर्मल आहे.)
4. मिळालेला **Web app URL** (`https://script.google.com/macros/s/…/exec`) कॉपी करा आणि `env.txt` मध्ये `SHEET_WEBHOOK_URL=` नंतर पेस्ट करा.
   `SHEET_TOKEN` हा `google_sheet_script.gs` मधल्या `TOKEN` सारखाच असला पाहिजे.
5. चाचणी:
   ```
   python agent.py sync
   ```
   `[sheet] Google Sheet updated: … new rows` असं दिसलं की सेटअप पूर्ण झाला.

स्क्रिप्टचा कोड नंतर बदलला तर **Deploy → Manage deployments → ✏️ → Version: New version → Deploy** करा. URL तोच राहतो.

---

## नवीन: वेब ॲप (सगळ्यांसाठी, लॉगिनसह)

`web/` फोल्डरमध्ये याच एजंटचं पूर्ण वेब ॲप आहे. लोक साइन अप करून, स्वतःचा Gmail जोडून, ब्राउझरमधूनच बिझनेस शोधू शकतात, मेल पाठवू शकतात आणि फॉलो-अप घेऊ शकतात. चालवायचं कसं आणि लाइव्ह कसं करायचं, ते `web/README.md` मध्ये आहे.

तुमच्या Mac वर चालवण्यासाठी:
```bash
cd ~/Downloads/lead-mailer-agent/web
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
DEV_MODE=1 python app.py
```
मग ब्राउझरमध्ये http://127.0.0.1:5000 उघडा.
