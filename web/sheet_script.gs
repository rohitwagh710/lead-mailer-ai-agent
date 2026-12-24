/**
 * Lead Mailer <-> Google Sheet connector
 * Open your sheet > Extensions > Apps Script, replace everything with this file, save,
 * then Deploy > New deployment > Web app (Execute as: Me, Who has access: Anyone).
 * If the first row is empty, the column headers are created for you.
 *
 * What it does:
 *  - New companies are appended with the next Lead ID (H013, H014, ...).
 *  - Existing rows are matched by Email (or Website) and only these are updated:
 *      Status (only while it is an agent status, so your manual statuses like "Meeting Booked" are kept),
 *      Date Contacted, Follow-up 1, Follow-up 2,
 *      and any EMPTY / "Not Found" / "Research Required" cell.
 *  - Remarks, Meeting Scheduled, Proposal Sent, Deal Value, links and formatting you typed are never overwritten.
 */
const TOKEN = 'PASTE_TOKEN_HERE';   // your private key from Lead Mailer > Settings > Google Sheet
const SHEET_NAME = 'Sheet1';         // the tab with your leads

const HEADERS = ['Lead ID', 'Company Name', 'Website Link', 'Contact Person', 'Designation', 'Industry', 'Email',
  'Phone', 'LinkedIn Profile', 'Lead Source', 'Country', 'Date Contacted', 'Follow-up 1', 'Follow-up 2', 'Status',
  'Meeting Scheduled', 'Proposal Sent', 'Expected Deal Value', 'Remarks'];
const AGENT_STATUSES = ['', 'ready for outreach', 'email not found', 'email sent', 'follow-up 1 sent',
  'follow-up 2 sent', 'replied', 'skipped', 'email bounced', 'unsubscribed', 'no response'];
const ALWAYS_UPDATE = ['date contacted', 'follow-up 1', 'follow-up 2'];
const PLACEHOLDER = /^(not (found|available|identified)|research required|n\/a|-)$/i;

function norm_(s) { return String(s == null ? '' : s).trim().toLowerCase(); }
function json_(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }
function emailKey_(v) { v = norm_(v); return v.indexOf('@') > 0 ? 'e:' + v : null; }
function siteKey_(v) {
  v = norm_(v).replace(/^https?:\/\//, '').replace(/^www\./, '').split('/')[0];
  return v.indexOf('.') > 0 ? 'w:' + v : null;
}
function cellText_(v, tz) {
  if (v instanceof Date) return Utilities.formatDate(v, tz, 'dd-MMM-yyyy');
  return String(v == null ? '' : v).trim();
}

function load_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sh = ss.getSheetByName(SHEET_NAME) || ss.getSheets()[0];
  if (sh.getLastColumn() === 0 || norm_(sh.getRange(1, 1).getValue()) === '') {
    sh.getRange(1, 1, 1, HEADERS.length).setValues([HEADERS]).setFontWeight('bold');
    sh.setFrozenRows(1);
  }
  const lastCol = sh.getLastColumn();
  const headers = sh.getRange(1, 1, 1, lastCol).getValues()[0].map(norm_);
  const n = Math.max(sh.getLastRow() - 1, 0);
  const data = n ? sh.getRange(2, 1, n, lastCol).getValues() : [];
  return { sh: sh, tz: ss.getSpreadsheetTimeZone(), headers: headers, data: data, lastCol: lastCol, n: n };
}

function doGet(e) {
  if (!e || !e.parameter || e.parameter.token !== TOKEN) return json_({ ok: false, error: 'wrong token' });
  const s = load_();
  const c = function (h) { return s.headers.indexOf(h); };
  const rows = s.data.map(function (r) {
    return { email: cellText_(r[c('email')], s.tz), website: cellText_(r[c('website link')], s.tz),
             status: cellText_(r[c('status')], s.tz) };
  });
  return json_({ ok: true, rows: rows });
}

function doPost(e) {
  let body;
  try { body = JSON.parse(e.postData.contents); } catch (err) { return json_({ ok: false, error: 'bad JSON' }); }
  if (body.token !== TOKEN) return json_({ ok: false, error: 'wrong token' });
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const s = load_();
    const c = function (h) { return s.headers.indexOf(norm_(h)); };
    if (c('company name') < 0 || c('email') < 0) return json_({ ok: false, error: 'header row not found' });

    // index existing rows
    const byEmail = {}, bySite = {};
    let maxId = 0, prefix = 'H', width = 3;
    s.data.forEach(function (r, i) {
      const ek = emailKey_(r[c('email')]); if (ek) byEmail[ek] = i;
      const sk = siteKey_(r[c('website link')]); if (sk && !(sk in bySite)) bySite[sk] = i;
      const m = String(r[c('lead id')] || '').trim().match(/^([A-Za-z]*)(\d+)$/);
      if (m) { prefix = m[1] || prefix; width = Math.max(width, m[2].length); maxId = Math.max(maxId, +m[2]); }
    });

    const newRows = [];
    let updated = 0;
    (body.rows || []).forEach(function (item) {
      const ek = emailKey_(item['Email']), sk = siteKey_(item['Website Link']);
      let idx = (ek && ek in byEmail) ? byEmail[ek] : undefined;
      if (idx === undefined && sk && sk in bySite) {
        const other = emailKey_(s.data[bySite[sk]][c('email')]);
        if (!other || !ek || other === ek) idx = bySite[sk];   // same website, not a different branch email
      }
      if (idx === undefined) {                                   // ---- new row
        maxId++;
        const row = s.headers.map(function () { return ''; });
        row[c('lead id')] = prefix + String(maxId).padStart(width, '0');
        Object.keys(item).forEach(function (h) { const j = c(h); if (j >= 0) row[j] = item[h]; });
        if (c('phone') >= 0 && row[c('phone')]) row[c('phone')] = "'" + row[c('phone')];  // keep as text
        s.data.push(row); newRows.push(row);
        const i = s.data.length - 1;
        if (ek) byEmail[ek] = i;
        if (sk && !(sk in bySite)) bySite[sk] = i;
        return;
      }
      if (idx >= s.n) return;                                     // duplicate inside this same batch
      const row = s.data[idx];
      let changed = false;
      Object.keys(item).forEach(function (h) {
        const j = c(h), val = item[h], key = norm_(h);
        if (j < 0 || val === '' || val == null) return;
        const cur = cellText_(row[j], s.tz);
        if (cur === String(val)) return;
        let write = false;
        if (key === 'status') write = AGENT_STATUSES.indexOf(norm_(cur)) >= 0;
        else if (ALWAYS_UPDATE.indexOf(key) >= 0) write = true;
        else write = (cur === '' || PLACEHOLDER.test(cur)) && !PLACEHOLDER.test(String(val));
        if (write) {
          s.sh.getRange(idx + 2, j + 1).setValue(key === 'phone' ? "'" + val : val);   // only this one cell
          row[j] = val; changed = true;
        }
      });
      if (changed) updated++;
    });

    if (newRows.length) s.sh.getRange(s.n + 2, 1, newRows.length, s.lastCol).setValues(newRows);
    return json_({ ok: true, added: newRows.length, updated: updated });
  } finally {
    lock.releaseLock();
  }
}
