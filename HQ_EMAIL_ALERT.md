# 總會「通告提示服務」電郵 → `cache.json` / `enrich.json`（2026-12-30）

## 點解要呢條路

2026-12-30 起 `scout.org.hk` 全站開到 Cloudflare 最強（SCOUTSHOP 被巴西 IP 攻擊之後嘅封鎖），
GitHub Actions（Azure）、Vercel（AWS）、Supabase（Fly.io）出口全部食 `403 / Just a moment...`，
總會列表同 PDF 都抽唔到。`cache.json` 嘅總會通告停在 2026-12-12。

但總會本身會寄「**通告提示服務**」電郵俾會員（`Circular Services`），每有新通告就寄一封，
電郵入面直接有：

```
傳訊及公共事務署通告
賽馬會青年領袖獎章計劃第二期：啟動禮暨同樂日
https://www.scout.org.hk/uploads/tc/circulars/27040/…第二期：啟動禮暨同樂日.pdf
```

**電郵唔經 scout.org.hk 網站**，所以唔受 Cloudflare 影響。Apps Script 喺用戶自己嘅 Google 帳戶
只讀 Gmail、寫 Google Sheet；CI 讀 Sheet 嘅 CSV 匯出，照抄入 JSON。全程唔需要碰總會網站。

## 抄到啲乜、抄唔到啲乜

| 欄位 | 來源 | 備註 |
| --- | --- | --- |
| `title` | 電郵連結文字 | NFKC 正規化（全形冒號→半形），同 `core.clean_title` 一致 |
| `pdf_url` | 電郵直連連結 | 統一轉無 `www`（對齊 cache 多數寫法），去 fragment |
| 日期 | **電郵收到日**（HKT） | 電郵有延遲，只供前端時間窗遞減，**唔係官網發出日**；`date_evidence` 寫明 |
| `section` | 電郵內分類標題（例如「傳訊及公共事務署通告」） | 存 `enrich.email_section` |
| 分類／標籤 | `subscription_tagging.extract_subscription_metadata(title)` | 只靠標題規則，冇 PDF 內文 |
| `deadline`／`audience`／`fee` | — | **留空**，等日後 PDF 補抽（`enrich.py --backfill` 唔會重抽，因為 tags 已齊） |

安全旗標（同 12 月離線 backfill 同一套）：

* `backfilled_at` ＋ `suppress_notifications: True` → 唔發 Web Push、唔上 Story；
* `core.merge_reviewed_backfills` 重建 cache 時保留返；
* `enrich.method = "hq-email-alert"`、`title_check = "verified"`；
* 冪等：cache 已有同一個通告（`www` 有無都當同一份）就略過。

## 部署（一次過，約 5 分鐘）

1. 開新 Google Sheet（名隨便，例如「童軍總會通告電郵」）。
2. **擴充功能 → Apps Script**，貼上 [`tools/hq_email_alert.gs`](tools/hq_email_alert.gs) 全部內容。
3. 揀 `setup` 再撳 **執行**，按提示授權 Gmail + Google Sheets（會開一個 `alerts` tab）。
4. 左邊「**觸發條件**」→ 新增觸發條件：
   * 函式：`checkHqEmailAlerts`
   * 事件來源：時間驅動 → 分鐘計時器 → 每 5 分鐘
5. **檔案 → 分享 → 共用 → 一般存取權「知道連結嘅任何人」→ 檢視者**。
6. 攞 `alerts` tab 嘅 gid（網址 `#gid=` 後面嗰串數字），拼 CSV 匯出連結：

   ```
   https://docs.google.com/spreadsheets/d/<SHEET_ID>/export?format=csv&gid=<ALERTS_GID>
   ```

7. GitHub repo → **Settings → Secrets and variables → Actions → New repository secret**：
   * 名稱：`HQ_EMAIL_SHEET_CSV`
   * 值：上面嗰條 CSV 匯出連結
   * （呢條 URL 冇機密——Sheet 入面只係公開通告嘅標題同網址。）

## 之後會點行

| 位置 | 行為 |
| --- | --- |
| `.github/workflows/hq-email-ingest.yml` | **每小時 45 分**（HKT）`load` → `ingest --publish`。冇新通告就唔會 commit（`data` branch 唔會多一堆空 commit）。 |
| `.github/workflows/scrape.yml` | 每日 00:15 HKT 喺 `load` 之後、`core.py` 之前跑一次 `ingest_email_notices.py`（同每日抓取一齊補漏）。 |
| `tools/local_scrape.py` | 本機補抓喺 `load` 之後、`core.py --force` 之前跑一次。 |

未設定 `HQ_EMAIL_SHEET_CSV` 時 script 會印 `未設定 HQ_EMAIL_SHEET_CSV，略過` 再 exit 0，
唔會影響每日抓取；攞唔到 CSV 只會 `::warning::`（要當失敗就加 `--strict`）。

## 本機試行

```bat
set HQ_EMAIL_SHEET_CSV=https://docs.google.com/spreadsheets/d/<SHEET_ID>/export?format=csv&gid=<ALERTS_GID>
python tools/ingest_email_notices.py --dry-run
```

想長期用就 `setx HQ_EMAIL_SHEET_CSV "https://…"`，或者喺 `run-local-scrape.bat` 加一行 `set "HQ_EMAIL_SHEET_CSV=…"`。

## 限制（講清楚先）

* **電郵收到日 ≠ 官網發出日**：前端時間窗會按電郵日遞減，最多差一日左右。
* **冇 deadline／audience**：要等 PDF 內容（agent 線、或日後 Cloudflare 放寬）先補得返。
* **電郵只寄會員／訂閱者**：如果某類通告唔寄電郵（例如只上網唔出 circular），呢條路都補唔到。
* **Apps Script 每 5 分鐘一次**只係抄 Gmail，唔會碰 scout.org.hk；`UrlFetchApp` 唔好用（Google IP 一樣被 Cloudflare 擋）。

## 相關檔案

* `tools/hq_email_alert.gs` — Apps Script（Gmail → Google Sheet）
* `tools/ingest_email_notices.py` — Sheet CSV → `cache.json` / `enrich.json`
* `test_ingest_email_notices.py` — 8 個測試（正規化、冪等、www 去重、enrich 會唔會重抽、`merge_reviewed_backfills` 保留）