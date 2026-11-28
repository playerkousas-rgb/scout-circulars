# IG POST 整張通告 PDF 頁 —— 決策文件（2026-11-28）

> 用戶意見：IG POST 用「整張通告 PDF 貼上去」比海報設計更好。
> 問題：之前 PDF 轉圖係用戶本機做；如果我哋伺服器轉完再推 IG（經 Vercel），會唔會爆？

## 結論（一句）

**可以做到，而且已經做到 —— 純用戶部機做，唔經 Vercel，唔會爆。**
伺服器轉圖（Vercel）係紅線，唔做。

## 已做（2026-11-28，呢個 branch）

分享面板 →「📄 轉換內文做圖」之後多咗「📸 IG POST 版（4:5）」掣：

- 整張通告頁放進 1080×1350 白底（contain-fit，唔裁頂／底，左右／上下留白）；
- 檔名加 `-igpost`，下載後直接貼去 IG POST；
- 同「轉換內文做圖」一樣，pdf.js 喺用戶瀏覽器 rasterize，canvas 合成，
  **零 function、零 storage、零上傳**；
- 「💾 全部版數」／合併 PDF 照舊用原版 A4 頁，唔受影響。

程式：`index.html` `igPostFitRect()`／`composeIgPostImage()`／
`renderPdfPageIgPostBlob()`；測試：`test_share_branch.js`（contain-fit 四個 case）。

## 連結／下載（同日補充：圖入面自帶入口）

IG 貼文 caption 嘅連結撳唔到，Story link sticker 又唔可以經 API 加，
所以 IG POST 圖底部加咗專用橫帶（210px，喺通告頁下面，唔蓋任何內容）：

- 右邊 **QR Code（170px）指去通告專屬頁**（`noticeQrUrlFor` 深鏈 `?n=`），
  睇圖嘅人掃一掃就睇到標題／截止／對象／費用，再開附件；
  唔係 PDF 直連 —— 圖本身已經係整張通告頁，再指去 PDF 等於重複；
- 左邊印落款＋「掃描 QR Code 睇通告詳情」；
- QR 畫唔到就改印「詳情連結見 Caption」；
- PDF 區加咗「複製 Caption」（三行文案＋詳情連結，可貼 caption 或第一個留言）。

其他渠道（已存在，唔使新做）：分享面板「複製連結」→ 手動發 Story 貼
link sticker；「📄 合併成一份 PDF」下載原通告合併版；海報版本身已有 QR。

## Story 9:16 整頁版（同日補充）

「📱 Story 版（9:16）」：整張通告頁放進 1080×1920，避開 IG 介面安全區
（頂 250 頭像列／底 360 回覆欄，同海報 Story 版一致），QR 橫帶停喺
回覆欄上面。檔名加 `-story`。

IG 實際限制（睇嘅人嗰邊）：

- Story／帖文都**冇「下載」掣**，睇嘅人只可以截圖（唔會通知發佈者）、
  轉發（帖文 → 分享去 Story；Story → DM 轉發）、收藏（帖文）；
- 密字通告用 **POST 比較方便睇**（可以碌大逐段睇），Story 會自動跳版、
  字細，適合做提醒／導去 POST 或掃 QR；
- 多版通告：POST 用 carousel 逐版碌，Story 就逐張連續發。

## 點解唔喺 Vercel 轉（會爆，唔係流量問題）

1. **Bundle／Storage 爆（真事故）**：伺服器轉 PDF 要 PyMuPDF（~110MB）之類。
   Vercel Python runtime 會將依賴裝入**每一個** function bundle，
   2026-09-17 就係咁爆到 Functions Storage 11.82GB / 10GB（見
   `VERCEL_STORAGE_CHECK_2026-09-19.md`）。`api/` 必須 100% 標準庫，
   `requirements.txt` 必須零依賴（bundle guard 每次 push 都驗）。
2. **回應／逾時／記憶體上限**：`api/pdf_proxy.py` 單次回應硬上限 4MB
   （Vercel ~4.5MB cap）、`maxDuration` 25 秒；200dpi rasterize 一頁
   1654×2339 canvas，伺服器做又慢又食記憶體。
3. **IG API 本身都要公開 URL**：Graph API 發佈唔接受二進制上傳，
   要先有公網可讀圖片 URL。Vercel function 產出圖片都冇地方放
   （零 storage 紅線），最後都係要經第二個儲存，繞一大圈。

而家 `api/pdf_proxy.py` 淨係做 byte bridge（bytes 過橋，CDN cache），
重嘢全部 client-side —— 呢個分工唔好推翻。

## 如果將來要「自動」發 IG POST（唔經 Vercel）

現有 IG Story 自動發佈已經唔經 Vercel：GitHub Actions 出圖
（`tools/render_story_templates.py` Pillow）→ Supabase 臨時公開 bucket →
Meta Graph API（`story-draft.yml`）。IG POST 自動化可以行同一條路：

- Actions 度用 Chromium／pdf.js（或 Pillow＋PyMuPDF，Actions 唔使驚 bundle）
  將 PDF 首版轉做 1080×1350 JPEG；
- 上 Supabase 臨時 bucket 攞公開 URL → Graph API `media_publish` 發 POST。

注意（同 Story 一樣）：

- POST caption 入面嘅連結**唔可以撳**；Story link sticker 亦唔可以經 API 加，
  「撳 Story → 專屬頁」閉環會斷（見 `IG出圖-交接-2026-09-23.md` 紅線 5）；
- A4 直向頁放進 4:5 會左右留白，字會細過海報版；
- 自動發佈係產品決定，唔係技術問題 —— 要做先同用戶確認，
  唔好靜靜加排程。

## 唔做嘅嘢

- ❌ Vercel function 轉 PDF 圖（爆 bundle／storage）
- ❌ `api/render.py` 復活（2026-09-16 已移除，唔好返轉頭）
- ❌ 將出圖搬去伺服器（零 function／零 storage／零上傳紅線維持）
