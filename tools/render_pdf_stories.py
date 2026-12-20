#!/usr/bin/env python3
"""PDF Story 出圖：PyMuPDF render PDF 第一頁 → 1080×1920 JPEG (IG Story 9:16).

User 2026-11-29: PDF full image as STORY (not POST). First page only,
single-image Story per notice. No QR, no footer credit — clean original
page on white canvas, contain-fit into Story safe zone (top 250 / bottom
360, same as index.html igPostLayout story mode: POSTER_W=1080,
POSTER_STORY_H=1920, page area y 250–1560).

Needs: pip install PyMuPDF pillow
CLI: --queue pdf-story-queue.json --out output [--failures-out failures.json]
產物：output/<today>/NN_<hash>.jpg + manifest.json

2026-12-15 deadlock fix（用戶回報「11 號之後 STORY 冇再出過」）：
hkscout-ekr.org 嘅 `?wpdmdl=` 下載連結對自定 UA
（scout-circulars-pdf-story/1.0）回 200 + HTML 唔係 PDF。當嗰條壞
item 唯一霸住 queue，舊版 render 全數失敗 → exit 1 → publish／
state save 全部 skip → checkpoint 永遠唔推進 → 同一條 item 日日重複、
一張 Story 都出唔到（2026-12-12 起卡死）。三道修正：
1. 失敗分類 permanent（404/410/400、非 PDF 內容、超大檔）versus
   transient（連線、timeout、403/429/5xx）；permanent 嘅 key 寫入
   --failures-out，由 workflow 落 state.failed「park」走，唔再霸 queue；
2. 逐項失敗照舊繼續處理其餘 item，完成迴圈就 exit 0（manifest 一定會寫），
   等 workflow 可以照常 publish 已出到嘅圖同 save state——任何單一壞連結
   都唔可以再令成條 pipeline 停擺。GITHUB_OUTPUT 會寫 rendered_count。

2026-12-16 UA fallback chain（run #16 診斷：7 條 scout.org.hk PDF 全部
即時 HTTP 403）：同一 runner、同一 urllib，① 舊自定 UA（12-12 04:28
run #12 出 KT91 實證）② enrich 簡短 UA（12-12 05:07 抽到 deadline
實證）都攞到同一批檔案，只有完整 Chrome UA 會 403——「完整瀏覽器字串 +
Python TLS 指紋 + 冇 sec-ch-ua/sec-fetch header」＝典型假瀏覽器 WAF
特徵。修法：fetch 改做 UA fallback chain，遇 403/429/5xx/非 PDF 就
順次換下一個 UA 重試（最多 3 個），全部唔得先按最後錯誤分類：
  ① 舊自定 UA — 本 workflow 成個歷史（11-29 至 12-12）都用佢，全 host 實證；
  ② enrich.py 簡短 UA — 12-12 runner 實證攞到 scout.org.hk PDF；
  ③ 完整 Chrome UA — 12-16 對 krscout/tme/twd 等 host 有效，但對
     scout.org.hk 會 403，只做最後 fallback（亦方便日後有 host 真係
     要求完整瀏覽器 UA）。
連線層錯誤（DNS/連不上/timeout）唔受 UA 影響，唔重試即刻記 transient，
避免單一死 host 拖慢成個 run。

2026-12-16 二次診斷（run 49621734842 @ 19:00 UTC，headSha 3f38586 已含
UA chain）：3 個 UA 對 scout.org.hk **全部 403** —— 封鎖根本唔係 UA
字串，係 TLS 指紋／雲端 IP 特徵層面（12-12 同 UA 同 runner 成功、
12-16 全滅，中間 WAF 改規則或者 IP 被標）。
第 4 層兜底：Playwright 真 Chromium fetch（真 JA3、真 sec-ch-ua/
sec-fetch headers，同 scrape.yml 日日用緊嘅瀏覽器同款）。urllib 鏈
所有 retryable 失敗（403 全滅／非 PDF 全滅／連線層錯誤）之後先試；
死連結（404/410/超大檔）仍然即停唔浪費。瀏覽器攞到非 PDF 或者都
失敗 → 用返 urllib 最後一個錯誤分類（403＝transient 聽日再試、
非 PDF＝permanent 照 park）。workflow 有「Install browser fallback
(optional)」step（continue-on-error —— 裝唔到都唔阻住 render，只係
冇呢層，行為等同之前）。

2026-12-18 三次診斷（run 50274882871：install 8 秒＝裝到；render
4 分 36 秒 ≈ 9 條 × 30 秒 expect_download 全部超時）：v1 等緊
download event，但 CF 返嘅係 interstitial/403 頁——冇 download。
同時 scrape.yml 每日 success（12-16/17/18）：scraper 用 core.py 嘅
Playwright recipe 同 runner 同 IP 照過 CF —— 即係 challenge 有解，
係 v1 冇跟 recipe。v2 修正：
① core.py 同款 launch args（--no-sandbox 等）＋ context（1920×1080、
   zh-HK locale、Accept-Language、收埋 navigator.webdriver）；
② 持久 download listener（challenge 解完 CF 自動 redirect 落 PDF，
   喺 settle wait 期間 fire 都接得住）；
③ 每轉 goto/reload → 隨機等 3-5 秒（等 JS challenge 解）→ 讀
   download／診斷；最多 4 轉，總预算 = timeout；
④ 失敗時印 ::warning:: 診斷行（HTTP status／content-type／page
   title／body 頭120 字）——GitHub annotations 經 API 讀到，下輪
   唔使再靠人肉掘 log。

2026-12-19 第 4 層：pdf-proxy 過橋（用戶點出正路「圖書館拿得到就
應該生到 PDF」）。新證據：tmw.scout-ntr.org.hk 都係 Cloudflare
（DNS 實證），連埋 scout.org.hk 一批 —— scrape 列舉頁照攞到、render
攞 /uploads/*.pdf 全部 403（3 UA + 真 Chromium v2 都死）。同一
批站、兩種資源兩種命運。修法：urllib 鏈之後、真 Chromium **之前**，
經圖書館自己條 `api/pdf_proxy.py` 攞 bytes —— Vercel egress 出口
（唔係被封嘅 GitHub runner IP）、名單制只 proxy cache.json 列出
嘅通告（queue 入面嘅全部入圍）、4MB 單響 + off/n 分片、%PDF 檢查。
- proxy 成功 → 直接用，唔使開瀏覽器（快 ~2 秒）；
- proxy 失敗 → ::warning:: annotation 記 status/body，落下一層
  真 Chromium；最終分類永遠係 urllib chain 嗰個（403=transient
  聽日再試、非 PDF=permanent 照 park）—— 零分類風險；
- 413 → 分片拼接（總量受 MAX_PDF_BYTES=20MB 管，超限 permanent）；
- PDF_PROXY_BASE env 指生產域名，默認
  https://scout-circulars-smcm.vercel.app（活躍圖書館，12-19 實測
  health OK；舊 scout-circulars.vercel.app 已停用）。

2026-12-19 browser v3（決定性診斷之後）：Supabase edge function
fetch-pdf 嘅 debug 實證 —— CF 對**所有雲端出口**一律彈 403 +
"Just a moment..." Managed Challenge（GitHub Azure=403、Vercel
AWS=415、Supabase Fly.io=403 全中招；乾淨 IP 則無 Referer/cookie
直接200 → Referer/session 理論排除，檔案從來冇事）。
v2 死因：每4秒 reload —— 挑戰解緊時 reload = 重置進度，永遠解唔完
（9 條 ×4 轉全滅）。v3 規則：
① goto 一次，挑戰存在期間**絕不 reload**（core.py 耐心 recipe）；
② 挑戰解完 CF 自動重放請求 → download event → 攞 PDF；
③ 「確定冇挑戰解緊」先 limited reload（≤2 次、間隔 ≥6 秒）；
④ 開局 401/403 但唔係挑戰頁 = 硬封 → 12 秒 fail-fast 唔白等；
⑤ 失敗 annotation 含 challenge 進度＋final title/body。
v3 run 判決：final title='請稍候...'（CF 挑戰繁中本地化版）→ headless
60 秒都解唔到 → Track1 死，轉 Track2。

2026-12-19 Track2（治本）：本機預抓 + storage cache。
- 背景：三雲端出口全被 CF Managed Challenge 擋死、headless 解唔到
  → 只有乾淨 IP（用家本機）拎到 PDF。
- layer-0：fetch_pdf 第一查 Supabase storage public 物件
  scout-pdf-story-temp/pdf-cache/<sha1(pdf_url)>.pdf —— 命中即用，
  成條 CF 鏈（urllib→proxy→browser）跳過；SUPABASE_URL 唔喺 env
  就自動 skip（舊 workflow／本地測試零影響）。
- 本機端：tools/cache_pdf_local.py + run-local-cache-pdfs.bat ——
  下載 state pending → 本機 fetch → 校 %PDF → 上載同一 path。
  object path 由 pdf_cache_object_path() 單一來源，兩邊共用。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

W, H = 1080, 1920
SAFE_TOP, SAFE_BOTTOM = 250, 360
PAGE_H = H - SAFE_TOP - SAFE_BOTTOM  # 1310
RENDER_ZOOM = 3.0
MAX_PDF_BYTES = 20 * 1024 * 1024
JPEG_QUALITY = 92

# 2026-12-15 首版：單一完整 Chrome UA → 12-16 run #16 證實會令
# scout.org.hk 403，改成 fallback chain（見 docstring ①②③ 次序）。
_ACCEPT = "text/html,application/pdf,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
FETCH_HEADER_SETS = [
    {
        "User-Agent": "scout-circulars-pdf-story/1.0",
        "Accept": "application/pdf,*/*",
    },
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": _ACCEPT,
    },
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": _ACCEPT,
        "Accept-Language": "en-HK,en;q=0.9,zh-HK;q=0.8,zh;q=0.7",
    },
]
# 明確死連結／死內容 → park 咗佢，唔好日日重試兼霸住 queue。
PERMANENT_HTTP_CODES = {400, 404, 405, 410, 451}


class FetchError(RuntimeError):
    """Fetch 失敗。

    permanent：死內容／死連結（換 UA 都冇用）→ workflow 會 park 走。
    ua_retryable：換 UA 有機會成功（403/429/5xx/非 PDF）→ chain 會再試。
    """

    def __init__(self, message: str, *, permanent: bool, ua_retryable: bool = False):
        super().__init__(message)
        self.permanent = permanent
        self.ua_retryable = ua_retryable


def notice_id(source_site: str, pdf_url: str) -> str:
    value = f"{source_site}\x1f{pdf_url}".encode("utf-8")
    hashed = 0xCBF29CE484222325
    for byte in value:
        hashed ^= byte
        hashed = (hashed * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{hashed:016x}"


def drive_direct_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname not in {"drive.google.com", "docs.google.com"}:
        return url
    m = re.search(r"/file/d/([\w-]+)", parsed.path)
    fid = m.group(1) if m else parse_qs(parsed.query).get("id", [""])[0]
    if fid:
        return f"https://drive.google.com/uc?export=download&id={fid}"
    return url


def _fetch_once(direct: str, original_url: str, headers: dict, timeout: int) -> bytes:
    """單次 fetch。

    HTTP 層／非 PDF 錯誤標 ua_retryable（換 UA 可能得）；
    連線層／超大檔唔受 UA 影響，即刻 raise。
    """
    req = Request(direct, headers=dict(headers))
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_PDF_BYTES + 1)
    except HTTPError as exc:
        permanent = exc.code in PERMANENT_HTTP_CODES
        raise FetchError(
            f"PDF fetch HTTP {exc.code}: {original_url}",
            permanent=permanent,
            ua_retryable=not permanent,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise FetchError(
            f"PDF fetch failed: {reason} ({original_url})",
            permanent=False,
            ua_retryable=False,
        ) from exc
    if len(data) > MAX_PDF_BYTES:
        raise FetchError(
            f"PDF exceeds {MAX_PDF_BYTES // 1048576}MB cap: {original_url}",
            permanent=True,
            ua_retryable=False,
        )
    if not data.startswith(b"%PDF"):
        # 200 + 非 PDF（HTML 中間頁／bot wall）：換下一個 UA 再試；
        # 全部 UA 都係咁 → 最後一次 raise 帶 permanent=True 會被 park。
        raise FetchError(
            f"Response is not PDF data: {original_url}",
            permanent=True,
            ua_retryable=True,
        )
    return data


# 第 4 層：圖書館自己條 PDF 橋（api/pdf_proxy.py，Vercel egress 出口）。
PDF_PROXY_DEFAULT_BASE = "https://scout-circulars-smcm.vercel.app"


def _proxy_get(target: str, timeout: int) -> tuple[int, bytes, str]:
    """GET proxy URL → (status, body, diagnostics)。status 0 = 連線層失敗。"""
    req = Request(target, headers={"Accept": "application/pdf,*/*"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(MAX_PDF_BYTES + 1), ""
    except HTTPError as exc:
        body = b""
        try:
            body = exc.read(1024)
        except Exception:
            pass
        return exc.code, body, body.decode("utf-8", "replace")[:200]
    except (URLError, TimeoutError, OSError) as exc:
        return 0, b"", str(exc)[:200]


def _fetch_via_proxy(url: str, timeout: int = 60) -> bytes:
    """經圖書館 pdf-proxy 攞 PDF bytes（見 docstring 12-19 第 4 層）。

    用 original url（唔係 drive_direct 化嘅 direct）—— proxy 名單
    就係 cache.json 存嘅原文，Drive 轉換由 proxy 自己做。
    """
    base = (os.environ.get("PDF_PROXY_BASE") or PDF_PROXY_DEFAULT_BASE).rstrip("/")
    target = f"{base}/api/pdf-proxy?u={quote(url, safe='')}"
    proxy_timeout = max(30, timeout)
    status, data, snip = _proxy_get(target, proxy_timeout)
    if status == 200 and data.startswith(b"%PDF"):
        if len(data) > MAX_PDF_BYTES:
            raise FetchError(
                f"PDF exceeds {MAX_PDF_BYTES // 1048576}MB cap: {url}",
                permanent=True,
            )
        return data
    if status == 413:
        # 單響 4MB 上限 → off/n 分片拼接；總量受 MAX_PDF_BYTES 管。
        chunks: list[bytes] = []
        off = 0
        while off < MAX_PDF_BYTES:
            n = min(4 * 1024 * 1024, MAX_PDF_BYTES - off)
            s_status, s_data, s_snip = _proxy_get(
                f"{target}&off={off}&n={n}", proxy_timeout
            )
            if s_status != 200:
                raise RuntimeError(
                    f"pdf-proxy slice status={s_status} off={off} body={s_snip}"
                )
            if not s_data:
                break
            chunks.append(s_data)
            off += len(s_data)
            if len(s_data) < n:
                break
        data = b"".join(chunks)
        if data.startswith(b"%PDF") and len(data) <= MAX_PDF_BYTES:
            return data
        raise RuntimeError(f"pdf-proxy slices non-PDF/oversize ({len(data)}B)")
    raise RuntimeError(f"pdf-proxy status={status} body={snip}")


def _page_looks_like_challenge(page) -> bool:
    """CF Managed Challenge 頁特徵偵測（title/body 標記）。"""
    try:
        title = page.title() or ""
        if "Just a moment" in title or "Checking" in title:
            return True
        head = page.content()[:1200]
        return (
            "Just a moment" in head
            or "cf-chl" in head
            or "challenge-platform" in head
        )
    except Exception:
        return False


def _fetch_via_browser(url: str, timeout: int = 60) -> bytes:
    """第 5 層：真 Chromium fetch v3（見 docstring 12-19 v3 段）。

    v2 死因：每4秒 reload —— CF「Just a moment...」JS 挑戰解緊時
    reload = 重置進度，永遠解唔完（9 條 ×4 轉全滅）。
    v3：goto 一次、挑戰期間絕不 reload、耐心等解；解完 CF 重放 →
    download → PDF；「確定冇挑戰解緊」先 limited reload；開局
    401/403 非挑戰頁 = 硬封12 秒 fail-fast；失敗 annotation 含
    challenge 進度＋final title/body。
    """
    from playwright.sync_api import sync_playwright

    start = time.monotonic()
    deadline = start + max(15, timeout)
    diag: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )
        try:
            context = browser.new_context(
                ignore_https_errors=True,
                viewport={"width": 1920, "height": 1080},
                locale="zh-HK",
                extra_http_headers={
                    "Accept-Language": "zh-HK,zh-TW;q=0.9,zh;q=0.8,en;q=0.7",
                },
            )
            # 收埋自動化特徵（CF bot score 其中一個訊號）。
            context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            page = context.new_page()
            page.set_default_timeout(30000)
            downloads: list = []
            page.on("download", downloads.append)

            def read_download():
                while downloads:
                    d = downloads.pop(0)
                    try:
                        data = Path(d.path()).read_bytes()
                    except Exception as exc:
                        diag.append(f"download-read:{type(exc).__name__}")
                        continue
                    if data.startswith(b"%PDF"):
                        if len(data) > MAX_PDF_BYTES:
                            raise FetchError(
                                f"PDF exceeds {MAX_PDF_BYTES // 1048576}MB cap: {url}",
                                permanent=True,
                            )
                        return data
                    diag.append(f"download non-PDF {len(data)}B")
                return None

            # goto 一次：download 開始會 abort 導航（ERR_ABORTED）＝預期。
            first_status = None
            try:
                resp = page.goto(
                    url,
                    wait_until="commit",
                    timeout=int(max(5.0, deadline - time.monotonic()) * 1000),
                )
                if resp is not None:
                    first_status = resp.status
                    diag.append(
                        f"a1 http={resp.status} "
                        f"ct={(resp.headers or {}).get('content-type', '?')}"
                    )
            except Exception as exc:
                message = str(exc)
                if "ERR_ABORTED" not in message and "Download" not in message:
                    diag.append(f"a1 goto:{type(exc).__name__}:{message[:120]}")

            challenge_seen = False
            last_challenge_log = 0.0
            reloads = 0
            last_reload = time.monotonic()
            while time.monotonic() < deadline:
                data = read_download()
                if data is not None:
                    return data
                now = time.monotonic()
                if _page_looks_like_challenge(page):
                    challenge_seen = True
                    if now - last_challenge_log >= 6:
                        last_challenge_log = now
                        diag.append(f"challenge solving t+{int(now - start)}s")
                else:
                    # 硬封（401/403 但唔係挑戰頁）→ 12 秒 fail-fast，唔白等。
                    if (
                        not challenge_seen
                        and first_status in (401, 403, 406, 429)
                        and now - start > 12
                    ):
                        diag.append(f"hard block http={first_status} — fail fast")
                        break
                    # 確定冇挑戰解緊 → 冇 download 過6秒先 limited reload（≤2）。
                    if now - last_reload > 6 and reloads < 2:
                        reloads += 1
                        last_reload = now
                        diag.append(
                            f"reload#{reloads} t+{int(now - start)}s "
                            f"(challenge_seen={challenge_seen})"
                        )
                        try:
                            page.reload(
                                wait_until="commit",
                                timeout=int(max(5.0, deadline - time.monotonic()) * 1000),
                            )
                        except Exception as exc:
                            diag.append(f"reload:{type(exc).__name__}:{str(exc)[:80]}")
                        continue
                page.wait_for_timeout(random.uniform(1200, 2200))

            data = read_download()
            if data is not None:
                return data
            try:
                diag.append(
                    f"final title={page.title()[:60]!r} body={page.content()[:150]!r}"
                )
            except Exception:
                pass
            summary = " | ".join(diag)[-600:]
            # ::warning:: 行會成為 run annotation，gh API 讀到——下輪唔使掘 log。
            print(f"::warning::browser fetch no PDF: {summary}", flush=True)
            raise RuntimeError(f"browser fetch no PDF ({len(diag)} diag steps)")
        finally:
            browser.close()


# --- Track2 layer-0：本機預抓 PDF cache（2026-12-19 CF 決裂後） ---
# Cloudflare Managed Challenge 封死所有雲端出口（GitHub Azure／
# Vercel AWS／Supabase Fly.io 全 403，headless 解唔到挑戰）→ 只有
# 乾淨 IP（用家本機）拎到 PDF。tools/cache_pdf_local.py 用同一個
# object path 上載；呢度 layer-0 命中就完全跳過 CF 鏈。
PDF_CACHE_BUCKET = "scout-pdf-story-temp"
PDF_CACHE_PREFIX = "pdf-cache"


def pdf_cache_object_path(url: str) -> str:
    """cache object 路徑 —— 本機上載同 CI layer-0 嘅單一來源。"""
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return f"{PDF_CACHE_PREFIX}/{digest}.pdf"


def _fetch_from_cache(url: str, timeout: int = 20) -> bytes | None:
    """layer-0：Supabase storage public 物件命中 → 直接用；miss → None。"""
    base = os.environ.get("SUPABASE_URL", "").rstrip("/")
    if not base:
        return None  # 冇 env（舊 workflow／本地測試）→ 自動 skip。
    cache_url = (
        f"{base}/storage/v1/object/public/{PDF_CACHE_BUCKET}/"
        f"{pdf_cache_object_path(url)}"
    )
    try:
        req = Request(
            cache_url,
            headers={"User-Agent": FETCH_HEADER_SETS[0]["User-Agent"]},
            method="GET",
        )
        with urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_PDF_BYTES + 1)
    except Exception:
        return None  # 404（未上載）／連線錯 → 走返原鏈。
    if not data.startswith(b"%PDF"):
        return None  # 垃圾物件唔好當 PDF 用。
    if len(data) > MAX_PDF_BYTES:
        raise FetchError(f"cached PDF exceeds cap: {url}", permanent=True)
    print(f"✅ cache hit ({len(data)}B) — skip CF chain: {url}", flush=True)
    return data


def fetch_pdf(url: str, timeout: int = 60) -> bytes:
    # Track2 layer-0：本機預抓 cache 命中 → 一嘢跳過 CF 全鏈。
    cached = _fetch_from_cache(url)
    if cached is not None:
        return cached
    direct = drive_direct_url(url)
    _p = urlsplit(direct)
    _quoted_path = quote(_p.path, safe="/%:@&=+$,~")
    direct = _p._replace(path=_quoted_path).geturl()
    last_error: FetchError | None = None
    for attempt, headers in enumerate(FETCH_HEADER_SETS, 1):
        try:
            return _fetch_once(direct, url, headers, timeout)
        except FetchError as exc:
            last_error = exc
            if exc.permanent and not exc.ua_retryable:
                # 404/410/超大檔：死連結，換 UA 同換瀏覽器都冇意義 → 即停。
                raise
            if not exc.ua_retryable:
                # 連線層錯誤：換 UA 冇用，但真瀏覽器 TLS 指紋唔同 → 跳去 browser。
                break
            if attempt < len(FETCH_HEADER_SETS):
                next_ua = str(FETCH_HEADER_SETS[attempt].get("User-Agent") or "")[:40]
                print(
                    f"⚠️ fetch attempt {attempt}/{len(FETCH_HEADER_SETS)} failed "
                    f"({exc}) — retrying with UA#{attempt + 1} ({next_ua}…)",
                    file=sys.stderr,
                )
    # 第 4 層：圖書館 pdf-proxy 過橋（12-19：CF 封晒 runner 所有客戶端；
    # 呢條係圖書館日日用緊嘅成功通道 —— Vercel egress 出口 + 名單制）。
    try:
        data = _fetch_via_proxy(url, timeout)
        print(f"✅ pdf-proxy fetched {len(data)} bytes: {url}", file=sys.stderr)
        return data
    except FetchError:
        raise  # 超大檔 permanent，即停
    except Exception as exc:
        # status/body 落 ::warning:: —— 成為 annotation，gh API 讀到。
        print(f"::warning::pdf-proxy failed: {exc}", flush=True)

    # 第 5 層：真 Chromium。urllib 全部 retryable 失敗（403 全滅／非 PDF
    # 全滅／連線層錯誤）先試；失敗就用返 urllib 最後一個錯誤做分類。
    try:
        data = _fetch_via_browser(direct, timeout)
        if len(data) > MAX_PDF_BYTES:
            raise FetchError(
                f"PDF exceeds {MAX_PDF_BYTES // 1048576}MB cap: {url}",
                permanent=True,
            )
        if data.startswith(b"%PDF"):
            print(f"✅ browser fallback fetched {len(data)} bytes: {url}", file=sys.stderr)
            return data
        print(
            f"⚠️ browser fallback got non-PDF ({len(data)} bytes) — using chain error instead",
            file=sys.stderr,
        )
    except FetchError:
        raise
    except Exception as exc:
        print(
            f"⚠️ browser fallback failed: {exc} — using chain error instead",
            file=sys.stderr,
        )
    raise last_error if last_error else RuntimeError(f"PDF fetch failed: {url}")


def render_first_page_jpeg(pdf_bytes: bytes) -> bytes:
    """Render PDF page 1 to 1080×1920 white-canvas JPEG (safe-zone contain-fit)."""
    import fitz
    from PIL import Image

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        if doc.page_count < 1:
            raise RuntimeError("PDF has no pages")
        page = doc.load_page(0)
        pix = page.get_pixmap(matrix=fitz.Matrix(RENDER_ZOOM, RENDER_ZOOM), alpha=False)
        page_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()

    scale = min(W / page_img.width, PAGE_H / page_img.height)
    w = max(1, round(page_img.width * scale))
    h = max(1, round(page_img.height * scale))
    resized = page_img.resize((w, h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    canvas.paste(resized, ((W - w) // 2, SAFE_TOP + (PAGE_H - h) // 2))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


def safe_stem(item: dict) -> str:
    raw = f"{item.get('source_site', '')}\x1f{item.get('pdf_url', '')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render PDF Story first-page JPEGs")
    ap.add_argument("--queue", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--failures-out", type=Path, default=None,
                    help="JSON list of per-item failures {key,title,pdf_url,error,permanent}")
    args = ap.parse_args(argv)

    queue = json.loads(args.queue.read_text(encoding="utf-8"))
    items = queue.get("items") or []
    if args.limit and args.limit > 0:
        items = items[: args.limit]
    today = queue.get("today") or "unknown"
    out_dir = args.out / today
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_items: list[dict] = []
    failures: list[dict] = []
    for idx, item in enumerate(items, 1):
        title = str(item.get("title") or "(untitled)")[:100]
        pdf_url = str(item.get("pdf_url") or "")
        try:
            pdf_bytes = fetch_pdf(pdf_url)
            jpeg_bytes = render_first_page_jpeg(pdf_bytes)
            filename = f"{idx:02d}_{safe_stem(item)}.jpg"
            (out_dir / filename).write_bytes(jpeg_bytes)
            nid = notice_id(str(item.get("source_site") or ""), pdf_url)
            manifest_items.append({
                "title": title,
                "source_site": item.get("source_site", ""),
                "pdf_url": pdf_url,
                "notice_id": nid,
                "key": item.get("key", ""),
                "instagram_file": filename,
            })
            print(f"✅ {idx}/{len(items)}: {title} → {filename} ({len(jpeg_bytes) // 1024}KB)")
        except Exception as exc:  # noqa: BLE001
            # 單項失敗唔可以拖垮成個 run（2026-12-12 卡死教訓）：繼續出其餘
            # item；permanent 失敗由 --failures-out 交畀 workflow park 走。
            permanent = bool(getattr(exc, "permanent", False))
            failures.append({
                "title": title,
                "key": str(item.get("key") or ""),
                "pdf_url": pdf_url,
                "error": str(exc),
                "permanent": permanent,
            })
            kind = "permanent" if permanent else "transient"
            print(f"❌ {idx}/{len(items)}: {title}: {exc} [{kind}]", file=sys.stderr)

    manifest = {
        "version": 1,
        "today": today,
        "generated_at": queue.get("generated_at", ""),
        "count": len(manifest_items),
        "items": manifest_items,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.failures_out:
        args.failures_out.parent.mkdir(parents=True, exist_ok=True)
        args.failures_out.write_text(json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8")
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as fh:
            fh.write(f"rendered_count={len(manifest_items)}\n")
    print(f"Rendered {len(manifest_items)} JPEGs, {len(failures)} failed → {out_dir}")
    if failures:
        permanent_count = sum(1 for f in failures if f.get("permanent"))
        print(
            f"Failures: {len(failures)} ({permanent_count} permanent → parked, "
            f"{len(failures) - permanent_count} transient → retry tomorrow)",
            file=sys.stderr,
        )
        for f in failures:
            print(f"  - {f['title']}: {f['error']}", file=sys.stderr)
        # Actions annotation：run 即使「成功」都見到有嘢 render 唔到。
        print(f"::warning::{len(failures)} PDF Story(s) failed to render ({permanent_count} permanent, parked)")
    # 2026-12-15：永別 exit 1——render逐項失敗照樣完成，等後面 publish／
    # state save 可以行落去。只有未處理嘅例外（manifest 寫唔到等）先會 nonzero。
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
