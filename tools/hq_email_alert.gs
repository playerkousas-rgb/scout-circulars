/**********************************************************************
 * 童軍總會「通告提示服務」電郵 → Google Sheet（2026-12-30）
 *
 * 背景：2026-12-30 起 scout.org.hk 全站開到 Cloudflare 最強，GitHub Actions /
 * Vercel / Supabase 嘅出口 IP 全部食「Just a moment...」，總會列表同 PDF 都
 * 抽唔到。但總會本身會寄「通告提示服務」電郵俾會員，電郵入面直接有通告名
 * （連結文字）＋ 直連 PDF 網址。
 *
 * 呢個 Apps Script 喺用戶自己嘅 Google 帳戶行——只讀 Gmail、寫 Google Sheet，
 * 完全唔經 scout.org.hk，所以唔受 Cloudflare 影響。CI 就讀 Sheet 嘅 CSV 匯出
 * （tools/ingest_email_notices.py），照抄入 cache.json / enrich.json。
 *
 * 部署（一次過，約 5 分鐘）：
 *   1. 開新 Google Sheet（名隨便，例如「童軍總會通告電郵」）。冇 alerts tab
 *      都唔緊要，script 會自己開。
 *   2. 擴充功能 → Apps Script，貼上呢個檔全部內容（取代原本嗰段 myFunction）。
 *   3. 揀 setup 再撳執行，按提示授權 Gmail + Google Sheets。
 *   4. 左邊「觸發條件」→ 新增觸發條件：
 *        函式：checkHqEmailAlerts
 *        事件來源：時間驅動 → 分鐘計時器 → 每 5 分鐘
 *   5. 檔案 → 分享 → 共用 → 一般存取權「知道連結嘅任何人」→ 檢視者。
 *   6. 攞 alerts tab 嘅 gid（網址 #gid= 後面嗰串數字），拼 CSV 匯出連結：
 *        https://docs.google.com/spreadsheets/d/<SHEET_ID>/export?format=csv&gid=<ALERTS_GID>
 *   7. GitHub repo → Settings → Secrets and variables → Actions →
 *      New repository secret：名稱 `HQ_EMAIL_SHEET_CSV`，值＝上面條 URL。
 *      （呢條 URL 本身冇機密——Sheet 入面只係公開通告嘅標題同網址。）
 *
 * 冇設定 secret 時 CI 會靜靜略過（exit 0），唔會影響每日抓取。
 **********************************************************************/

var SHEET_NAME = 'alerts';
var TZ = 'Asia/Hong_Kong';
var LOOKBACK_DAYS = 4;
var CIRCULAR_RE = /\/uploads\/tc\/circulars\/\d+\//i;
var HEADER = ['received_at', 'emailed_at', 'subject', 'section', 'title', 'pdf_url', 'message_id', 'ingested_at'];
var PDF_URL_COL = 6;  // 1-based：alerts tab 第 6 欄

/** 一次過 setup：開表、寫表頭、即刻抄一次。 */
function setup() {
  var sheet = alertsSheet_();
  checkHqEmailAlerts();
  Logger.log('setup done: ' + sheet.getName() + ' rows=' + sheet.getLastRow());
}

/** 每 5 分鐘由觸發器呼叫。回傳今次新增幾多行。 */
function checkHqEmailAlerts() {
  var sheet = alertsSheet_();
  var seen = knownUrls_(sheet);
  // 三個條件取「或」：電郵主旨「Circular Services」／內文「通告提示服務」／
  // 寄件人係 scout.org.hk —— 總會日後改郵件模板都唔會靜靜哋漏。
  var query = 'newer_than:' + LOOKBACK_DAYS +
    'd (subject:"Circular Services" OR "通告提示服務" OR from:scout.org.hk)';
  var threads = GmailApp.search(query, 0, 50);
  var rows = [];
  for (var t = 0; t < threads.length; t++) {
    var msgs = threads[t].getMessages();
    for (var i = 0; i < msgs.length; i++) {
      collectMessage_(msgs[i], seen, rows);
    }
  }
  if (!rows.length) return 0;
  sheet.getRange(sheet.getLastRow() + 1, 1, rows.length, HEADER.length).setValues(rows);
  return rows.length;
}

function alertsSheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName(SHEET_NAME);
  if (!sheet) sheet = ss.insertSheet(SHEET_NAME);
  if (sheet.getLastRow() === 0) {
    sheet.appendRow(HEADER);
    sheet.getRange(1, 1, 1, HEADER.length).setFontWeight('bold');
  }
  return sheet;
}

function knownUrls_(sheet) {
  var last = sheet.getLastRow();
  var out = {};
  if (last < 2) return out;
  var values = sheet.getRange(2, PDF_URL_COL, last - 1, 1).getValues();
  for (var i = 0; i < values.length; i++) {
    var url = normalizeUrl_(values[i][0]);
    if (url) out[url] = true;
  }
  return out;
}

/** 對齊 cache.json 嘅寫法：https、無 www、去 fragment／entities。 */
function normalizeUrl_(raw) {
  var url = String(raw || '').trim().replace(/^<|>$/g, '').replace(/&amp;/g, '&');
  if (url.indexOf('//') === 0) url = 'https:' + url;
  url = url.replace(/^http:\/\//i, 'https://');
  url = url.replace(/^https:\/\/www\./i, 'https://');
  return url.replace(/#.*$/, '');
}

function collectMessage_(msg, seen, out) {
  var plain = msg.getPlainBody() || '';
  var anchorTitles = anchorTitleMap_(msg.getBody() || '');
  var emailedAt = Utilities.formatDate(msg.getDate(), TZ, 'yyyy-MM-dd HH:mm');
  var receivedDate = Utilities.formatDate(msg.getDate(), TZ, 'yyyy-MM-dd');
  var subject = msg.getSubject() || '';
  var messageId = msg.getId() || '';
  var ingestedAt = Utilities.formatDate(new Date(), TZ, 'yyyy-MM-dd HH:mm');

  var section = '';
  var lines = plain.split(/\r?\n/);
  for (var i = 0; i < lines.length; i++) {
    var line = lines[i].trim();
    if (!line) continue;
    var urls = line.match(/https?:\/\/[^\s<>"')]+/g) || [];
    if (!urls.length) {
      // 分類標題：電郵裏面嗰行「傳訊及公共事務署通告」咁嘅短行。
      if (line.length <= 30 && /通告$/.test(line)) section = line;
      continue;
    }
    for (var j = 0; j < urls.length; j++) {
      var url = normalizeUrl_(urls[j]);
      if (!CIRCULAR_RE.test(url) || seen[url]) continue;
      var title = anchorTitles[url] || titleFromLine_(line, urls[j]);
      if (!title) continue;
      seen[url] = true;
      out.push([receivedDate, emailedAt, subject, section, title, url, messageId, ingestedAt]);
    }
  }
}

/** 由 HTML body 攞 <a href=…>標題</a>：電郵入面嘅通告名就係連結文字。 */
function anchorTitleMap_(htmlBody) {
  var out = {};
  var re = /<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>([\s\S]*?)<\/a>/gi;
  var m;
  while ((m = re.exec(htmlBody))) {
    var url = normalizeUrl_(m[1]);
    if (!CIRCULAR_RE.test(url)) continue;
    var text = stripTags_(m[2]);
    if (text && !out[url]) out[url] = text;
  }
  return out;
}

/** 純文字電郵冇 HTML 連結文字時嘅後備：URL 隔離嗰段字當標題。

    一定要用「電郵原文嗰條 URL」（rawUrl）去搵位置——normalizeUrl_ 之後
    會冇咗 www.，再攞正規化後嘅 URL 去 indexOf 就會搵唔到、撞錯位。
*/
function titleFromLine_(line, rawUrl) {
  var idx = line.indexOf(rawUrl);
  if (idx < 0) idx = line.indexOf(rawUrl.replace(/^https?:\/\//i, ''));
  if (idx < 0) return '';
  var title = idx > 0 ? line.slice(0, idx) : line.slice(idx + rawUrl.length);
  return title
    .replace(/[\s<>,，:：;；]+$/g, '')
    .replace(/^[\s<>,，:：;；]+/g, '')
    .trim();
}

function stripTags_(html) {
  return String(html || '')
    .replace(/<br\s*\/?>/gi, ' ')
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/g, ' ')
    .replace(/&amp;/g, '&')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/\s+/g, ' ')
    .trim();
}