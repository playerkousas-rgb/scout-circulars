#!/usr/bin/env python3
"""
全港童軍通告自動化圖書館 v5.6.20 — 核心爬蟲引擎 (core.py)
========================================================
目標只有一個：未來總會 / 地域 / 區會一有新更新，就能穩定抓回來給成員看到。


  1. 極度嚴格的錯誤通報機制：任何連線異常、403、404 皆會觸發 has_errors=true
  2. 確保爬蟲只增不減，徹底隔離舊資料覆寫風險

v5.6.24 核心修復 (2026-09-19):
  1. extract_detail_assets 支援古典 HTML 自動跳轉 <meta http-equiv="refresh"
     content="0; url=…">：將軍澳區嘅內頁 /notice/?nid=207 係「空殼」——
     <body> 完全空、冇 <a>、冇 <iframe>，只有 meta refresh 跳去真 PDF
     （https://hkscout-tko.org/notice/2026/prog_207.pdf）。舊碼見空 body 就當
     「內頁攞唔到」，fail-soft 保留 /notice/?nid=207 當成 PDF 網址寫入 cache.json，
     而 enrich.py 只肯處理 .pdf 結尾嘅網址 → enrich.json 永遠冇將軍澳區資料。
  2. 記錄只增不減、唔會互相取代：今次跟到內頁真檔案，就寫真檔案嗰條 URL；
     下次跟唔到（站方對 datacenter IP 回 500 等）就照寫內頁 URL。同一張卡
     可能因此有兩筆（一條內頁、一條真檔案），呢個係刻意嘅 —— 我哋要嘅係
     「全」：站方一時掃到一時掃唔到，兩邊都係當日嘅真相，用戶見到多一張
     一樣嘅卡無傷大雅。cache 只會按 (source_site, pdf_url) 去重，
     絕對唔會因為「同一張卡」而收起或改寫任何記錄。

v5.6.20 核心修復 (2026-08-13):
  1. wordpress_api: 第一頁 3 次重試（403/429/5xx/網路異常），改用 SESSION 完整瀏覽器標頭
  2. wordpress_api: 新增 fallback_urls — API 被擋時改抓 HTML 通告頁，唔再「第一頁 fail 即整站紅」
     （港島西區 → circular2026/、慈雲山區 → 主頁）
  3. 九龍地域: 取消強迫 Playwright（HTML 已 server-render），requests 優先、PW 只作 fallback；
     wait_strategy 由 networkidle 改 selector(table)，避免 analytics 令 networkidle 永遠等唔完

v5.6.15 核心修復 (2026-08):
  1. 部分特殊 type 失敗時 fall through 而非 return None
  2. expected_empty 指紋保留空白 hash
  3. pw_used 計數修正
  4. 來源間延遲增至 random 1.5~4.0s
  5. enrich.py find_date 日曆驗證
  6. sources.json 補回青衣區

v5.6.14 核心修復 (2026-06):
  1. 更新 sources.json 針對多個改版網站:
     - 九龍城區 (klcscout.hk/circular): .datagrid 容器 + 強制PW + 更好標題選擇器
     - 旺角區: 更新至正確通告及表格下載子頁 + 強制PW + 廣義選擇器
     - 秀茂坪區: 更新url至首頁最新消息 (含實際PDF)
     - 港島西區: 更新至 circular2026/ 直接抓最新PDF表格
     - 大嶼山區 (Wix): 加大超時至90s + fingerprint + 滾動等待
  2. Playwright 增強: 自動滾動 + 針對Google/Wix/klcscout 額外等待時間，幫助動態載入
  3. 保留原有所有穩定邏輯

v5.6.13-fix 核心修復:
  1. Playwright 增加超時到 60 秒
  2. 模擬真實瀏覽器頭和行為
  3. 添加隨機等待降低風控
  1. 無條件在 HTTP 錯誤/異常時自動降級 Playwright
  2. 解決 GitHub Actions IP 被屏蔽問題:
  1. 恢復 HTTP 錯誤/異常時自動降級 Playwright 的邏輯:
  1. 強化 WP API 分頁參數相容性
  2. 更新 GENERIC_DOWNLOAD_TITLES 以支援更多免篩選字詞 (如 pdf格式)
  3. 修復 WP API 的通告名稱合併與覆寫邏輯

v5.4 核心升級:
  1. 不再只抓 PDF，改抓「可下載資產」(downloadable assets)
  2. 列表頁 + 內頁兩階段作業
  3. 指紋比對仍然保留，用來極速跳過沒變動頁面
  4. 來源隔離：唯一鍵改為 (source_site, pdf_url)
  5. cache.json 改為按來源分組 data[source]，並保留 notices 扁平輸出作兼容
  6. 前端 / GitHub Raw / 本地 cache 都可以讀同一份 cache.json

注意:
  - 為兼容你現有 Supabase schema 與欄位名，資產網址欄位仍叫 pdf_url
  - 但語義上它已經代表「downloadable asset url」，不再只限 PDF
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import random
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

# HKT
HKT = ZoneInfo("Asia/Hong_Kong")

def hkt_now():
    return datetime.now(HKT)

def hkt_today_str():
    return datetime.now(HKT).strftime("%Y-%m-%d")

def hkt_now_str():
    return datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S")
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlparse, urlunparse

try:
    import requests
except ImportError:
    requests = None

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

# ─── Playwright (optional, lazy import) ───────────────────
_playwright_available = False
try:
    from playwright.sync_api import sync_playwright
    _playwright_available = True
except ImportError:
    pass

# ─── 路徑配置 ─────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
SOURCES_PATH = BASE_DIR / "sources.json"
CACHE_PATH = BASE_DIR / "cache.json"
FINGERPRINTS_PATH = BASE_DIR / "fingerprints.json"

# ─── Supabase 配置 ────────────────────────────────────────
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
SUPABASE_TABLE = "scout_notices"
USE_SUPABASE = bool(SUPABASE_URL and SUPABASE_KEY)

# ─── HTTP Session ─────────────────────────────────────────
SESSION = requests.Session() if requests is not None else None
if SESSION is not None:
    SESSION.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.9",
        "Accept-Language": "zh-HK,zh-TW;q=0.9,zh;q=0.8,en;q=0.7",
    })

DOWNLOAD_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".rtf", ".csv"
}
IGNORE_FILE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp",
    ".mp4", ".mp3", ".mov", ".avi", ".webm"
}
BAD_TITLE_FRAGMENTS = {"é", "ś", "ă", "æ", "°", "â", "ã"}
NAV_TEXT_PATTERNS = [
    "首頁", "主頁", "home", "更多", "read more", "詳情", "詳閱", "查看",
    "上一頁", "下一頁", "prev", "next", "facebook", "instagram", "youtube",
    "whatsapp", "分享", "share", "聯絡", "contact", "登入", "login",
    "register", "訂閱", "搜尋", "search", "menu", "download", "下載附件"
]
SOCIAL_HOST_PATTERNS = [
    "facebook.com", "instagram.com", "youtube.com", "wa.me", "twitter.com",
    "x.com", "linkedin.com", "t.me"
]
GENERIC_DOWNLOAD_TITLES = {
    "下載", "download", "檔案下載", "file download", "附件", "attachment",
    "按此下載", "download here", "here", "click here", "pdf格式", "(pdf格式)", "doc格式", "(doc格式)",
    "通告", "表格", "[通告]", "[表格]", "下載通告", "通告下載", "點擊下載", "點擊下載通告", "按此下載通告",
    "查看", "詳情", "更多資訊", "read more", "詳閱",
    "連結", "通告連結", "報名連結", "下載連結", "link",
    # 檔案託管服務嘅操作動詞（Google Drive 連結尾段就係 /view）
    "view", "preview", "open", "檢視", "開啟", "預覽", "瀏覽", "view file", "open file"
}
ARTICLE_SOURCE_TYPES = {
    "home_news", "wordpress", "wordpress_archive", "wordpress_category",
    "wordpress_dynamic", "wordpress_elementor", "wordpress_post",
    "joomla_category", "joomla_archive", "modern_cms"
}

# ─── Playwright browser singleton ────────────────────────
_pw_browser = None
_pw_controller = None


@dataclass
class FetchResult:
    url: str
    html: str
    engine: str
    status_code: int = 200


def get_browser():
    global _pw_browser, _pw_controller
    if _pw_browser is not None:
        return _pw_browser
    if not _playwright_available:
        return None
    _pw_controller = sync_playwright().start()
    _pw_browser = _pw_controller.chromium.launch(
        headless=True,
        args=[
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ],
    )
    return _pw_browser


def close_browser():
    global _pw_browser, _pw_controller
    if _pw_browser:
        try:
            _pw_browser.close()
        except Exception:
            pass
        _pw_browser = None
    if _pw_controller:
        try:
            _pw_controller.stop()
        except Exception:
            pass
        _pw_controller = None


# ─── 文字 / URL 工具 ──────────────────────────────────────
def normalize_text(value: str) -> str:
    value = html_lib.unescape(value or "")
    value = unicodedata.normalize("NFKC", value)
    value = value.replace("\u00a0", " ")
    value = re.sub(r"[\u200b-\u200f\ufeff]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


# 2026-10-09：港島南區等 Google Sites 把整份通告內文貼咗做連結文字
# （「深資及樂行童軍支部 活動名稱: 靜觀品茶工作坊 活動日期:2026年 10 月 25 日
# (星期 日 ) 截止日期:… 參加資格: … 通告下載」）。呢類「欄位表」唔可以當標題：
# 認到「活動名稱」欄位就抽取欄位值（「靜觀品茶工作坊」）做標題。
# 欄位值盡量喺下一個欄位標籤之前停；值太長（>40 字）就當唔係欄位表，維持原狀。
ACTIVITY_NAME_FIELD_RE = re.compile(r"活動名稱\s*[:：]\s*(.+)")
ACTIVITY_NAME_FIELD_LABELS_RE = re.compile(
    r"活動日期|截止日期|報名日期|活動時間|截止時間|活動地點|活動內容|參加資格|參加對象|"
    r"報名方法|報名表格|費用|名額|備註|查詢|通告下載"
)


def extract_activity_name_title(raw_title: str) -> Optional[str]:
    """欄位表式標題（「…活動名稱: X 活動日期:…」）→ 抽 X 做標題。

    只喺「活動名稱」之後仲跟住另一個欄位標籤（活動日期／截止日期／參加資格
    之類）先生效——淨係有「活動名稱」四字而冇欄位結構嘅真標題唔會被斬。
    """
    title = normalize_text(raw_title or "")
    m = ACTIVITY_NAME_FIELD_RE.search(title)
    if not m:
        return None
    remainder = m.group(1)
    if not ACTIVITY_NAME_FIELD_LABELS_RE.search(remainder):
        return None
    value = ACTIVITY_NAME_FIELD_LABELS_RE.split(remainder, maxsplit=1)[0]
    value = value.strip(" ：:-–—　")
    if not (2 <= len(value) <= 40):
        return None
    return value


def is_generic_download_title(title: Optional[str]) -> bool:
    title = normalize_text(title or "").lower()
    if not title:
        return True
    # 裸網址（例如 WordPress 編輯直接貼 https://.../xxx.pdf 做超連結文字）唔算通告副標題
    if re.match(r"^(?:https?://|www\.)", title):
        return True
    # 剝走外圍裝飾括號／箭嘴（如 >>連結<<、[通告下載]、通告連結<）再比對
    stripped = re.sub(r"^[\[\]()（）【】<>《》「」『』»«›‹\s\-–—:：]+|[\[\]()（）【】<>《》「」『』»«›‹\s\-–—:：]+$", "", title)
    return title in GENERIC_DOWNLOAD_TITLES or stripped in GENERIC_DOWNLOAD_TITLES


def clean_title(raw_title: str, config: Dict[str, Any]) -> Optional[str]:
    title = normalize_text(raw_title)
    if not title:
        return None

    # strip common brackets from link texts like [通告]
    title = re.sub(r'^\[|\]$', '', title).strip()

    # URL 解碼
    title = unquote(title)
    
    # 移除句尾的副檔名
    title = re.sub(r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z|rtf|csv)$", "", title, flags=re.I).strip()
    
    # 移除 Apache index 常見的截斷後綴
    title = re.sub(r"\.\.>$", "", title)
    title = re.sub(r"\.\.&gt;$", "", title)
    title = re.sub(r"\.\.$", "", title)
    
    # 將底線替換為空白
    title = title.replace("_", " ")
    title = re.sub(r"\s+", " ", title).strip()

    # 2026-10-17：Google Sites 嵌入 Drive 檔案時，連結文字自帶「Drive, 」前綴
    # （例：「Drive, PFD2627VS004 政制探究及民政訓練班」）。呢個係介面字眼唔係標題，
    # 入庫前剷走；區會編號／年度（PF、PFD2627VS004、2026-27）係通告名一部份，要留。
    title = re.sub(r"^\s*Drive\s*,\s*", "", title, flags=re.I).strip()

    # 移除句尾嘅檔名日期標籤後綴（如旺角區 Google Drive 檔名「… - 通告07.10」「… - 通告 07/10」）
    # 及連結標籤後綴（如大埔北區 WordPress「… - 連結」「… - >>連結<<」「… - 通告連結」「… - https://...」）
    title = re.sub(r"\s*[-–—]\s*通告\s*[（(]?\d{1,4}(?:[./\-\s]\d{1,4})*[)）]?$", "", title).strip()
    title = re.sub(r"\s*[-–—]\s*[>»<\s]*(?:通告|報名|下載)?連結[<«>\s]*$", "", title).strip()
    title = re.sub(r"\s*[-–—]\s*https?://\S+$", "", title, flags=re.I).strip()

    # 2026-10-09：欄位表式連結文字（「…活動名稱: 靜觀品茶工作坊 活動日期:… 通告下載」）
    # 認到「活動名稱」欄位就抽欄位值做標題，唔好用成段內文（見
    # extract_activity_name_title）。
    activity_name_title = extract_activity_name_title(title)
    if activity_name_title:
        title = activity_name_title

    # 智能移除童軍通告編號前綴 (例如 TPN/CIR/VS/2627/003 或 TPN CIR S 2526 006)
    # 匹配: 2-5個英文字母 + (可選的英文部門代號) + 2-4位數字年份 + 2-3位數字序號
    prefix_pattern = r"^[A-Za-z]{2,5}[/\-_\s]+(?:[A-Za-z]{1,4}[/\-_\s]+)*\d{2,4}[/\-_\s]+\d{2,3}[a-zA-Z]?\s*[/\-_\s]*"
    cleaned_title = re.sub(prefix_pattern, "", title).strip()
    
    # 如果移除前綴後還有剩下真正的文字，就使用乾淨的標題；否則保留原樣(以免完全沒有標題)
    if len(cleaned_title) > 2:
        title = cleaned_title

    regex = config.get("title_filter_regex")
    if regex:
        try:
            title = re.sub(regex, "", title).strip()
        except re.error:
            pass

    for pattern in (config.get("exclude_patterns") or []):
        if pattern and pattern.lower() in title.lower():
            return None

    for bad in BAD_TITLE_FRAGMENTS:
        if bad in title:
            return None

    if is_generic_download_title(title):
        return None

    if re.fullmatch(r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}", title):
        return None
    if re.fullmatch(r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4}", title):
        return None
    # 只拒絕「欄位標題」本身。若用 substring 匹配，屯門東區
    # 「2027年功績獎勵及感謝狀提名 - 區會提名截止日期」會被整句丟棄，
    # 標題欄一空就誤配到隔壁「深資童軍消防訓練班」。
    header_like_titles = {
        "通告日期", "截止日期", "活動/訓練班名稱", "活動／訓練班名稱",
        "發出日期", "通告名稱", "教材名稱", "單位/支部", "單位／支部",
    }
    if title.strip(" ：:　") in header_like_titles:
        return None

    min_len = int(config.get("min_title_length") or 4)
    if len(title) < min_len:
        return None

    return title


# 檔案託管服務的 URL 尾段唔係檔名，攞嚟做標題只會得出 "view"/"preview" 之類嘅垃圾。
# 例：https://drive.google.com/file/d/<id>/view → 尾段 "view"
URL_TAIL_NOT_A_FILENAME = {
    "view", "preview", "edit", "open", "share", "download", "viewform",
    "file", "d", "uc", "index", "default", "detail", "details",
    # Google 服務嘅路徑類型段（/document/d/<id>/edit、/spreadsheets/d/<id>/edit …）
    "document", "documents", "spreadsheets", "presentation", "forms", "drive",
    "folder", "folders", "e", "u", "a", "usp", "sharing", "copy", "template",
}


def looks_like_opaque_id(seg: str) -> bool:
    """判斷一段路徑係咪隨機 ID（Google Drive file id、UUID、hash 等），而非人睇得明嘅檔名。

    Google Drive id 例：1Um6PXr5OXZa5bg4zJIPQIrVJDs-mTdh6（33 字，含 '-' 但無空格／副檔名）
    真檔名例：2026-07-18_annual-meeting.pdf（有副檔名）、周年大會通告（中文）
    """
    if len(seg) < 16:
        return False
    if re.search(r"[\u4e00-\u9fff]", seg):        # 有中文 → 係真標題
        return False
    if re.search(r"\.[A-Za-z0-9]{2,4}$", seg):    # 有副檔名 → 係真檔名
        return False
    if " " in seg:                                 # 有空格 → 係真標題
        return False
    # 大小寫混雜且夾雜數字＝典型隨機 ID；真檔名通常靠 - 或 _ 分隔成有意義嘅字
    words = [w for w in re.split(r"[-_]", seg) if w]
    has_mixed_case = any(re.search(r"[a-z]", w) and re.search(r"[A-Z]", w) for w in words)
    has_digit = any(re.search(r"\d", w) for w in words)
    long_token = max((len(w) for w in words), default=0) >= 12
    return (has_mixed_case and has_digit) or long_token


def fallback_title_from_url(url: str, config: Dict[str, Any]) -> Optional[str]:
    path = unquote(urlparse(url).path)
    segments = [s for s in path.split("/") if s]
    if not segments:
        return None

    # 由尾向前搵第一段似檔名嘅；跳過 view/preview/edit 等操作動詞同純 ID。
    # 全部段都唔似檔名就回 None，等上游改用「無標題」而唔係砌個假標題出嚟。
    filename = None
    for seg in reversed(segments):
        if seg.lower() in URL_TAIL_NOT_A_FILENAME:
            continue
        if looks_like_opaque_id(seg):
            continue
        filename = seg
        break

    if not filename:
        return None

    filename = re.sub(r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z|rtf|csv)$", "", filename, flags=re.I)
    filename = filename.replace("_", " ").replace("-", " ")
    return clean_title(filename, config)




def salvage_title_from_text(text: str, config: Dict[str, Any]) -> Optional[str]:
    text = normalize_text(text)
    if not text:
        return None

    # 移除常見日期前綴
    patterns = [
        r'^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\s+',
        r'^\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4}\s+',
        r'^\d{4}年\d{1,2}月\d{1,2}日\s*',
        r'^\d{4}-\d{1,2}-\d{1,2}\s*',
    ]
    for pat in patterns:
        text = re.sub(pat, '', text).strip()

    # 移除常見分類 / 編號 / 狀態 / 操作字樣
    text = re.sub(r'[A-Z]{2,8}/\d{2}-\d{2}/[A-Z]{1,4}', ' ', text)
    text = re.sub(r'[A-Z]{2,8}\d{2,4}[A-Z-]*', ' ', text)
    text = re.sub(r'(活動與訓練通告|行政通告|特別通告)第\s*\d+[/-]\d+\s*號', ' ', text)
    text = re.sub(r'(已經結束|接受報名|即將進行|檢視|開啟|下載)', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()

    # 單欄位表格的支部標籤常在標題前面
    text = re.sub(r'^(區會|區|地域總部|小童軍|幼童軍|童軍|深資童軍|樂行童軍)\s+', '', text).strip()
    if text in {'行政通告', '特別通告', '公布', '地域總部', '刊物', '通告', '區會', '小童軍', '幼童軍', '童軍', '深資童軍', '樂行童軍'}:
        return None
    if re.fullmatch(r'[A-Za-z]{2,10}(?:[/-][A-Za-z0-9]{1,10}){1,6}', text):
        return None
    if re.fullmatch(r'[A-Za-z]{2,12}\d{2,8}[A-Za-z-]*', text):
        return None
    text = re.sub(r'^(小|幼|童|深|樂)\s+', '', text).strip()

    # 遇到分類/受眾/百分比編碼等長尾噪音就截斷
    cut_tokens = [
        ' 所有成員', ' 小童軍,', ' 幼童軍,', ' 童軍,', ' 深資童軍,', ' 樂行童軍,',
        ' 行政通告', ' 特別通告', ' 活動/訓練', ' 地域總部 / 刊物',
        ' 九龍地域最新消息', ' announcement ', ' 活動與訓練 ', ' 活動／課程之報名須知 '
    ]
    for token in cut_tokens:
        if token in text:
            left = text.split(token, 1)[0].strip()
            if left:
                text = left
                break

    if '%e' in text.lower():
        text = re.split(r'\s+%[0-9a-fA-F]{2}', text, maxsplit=1)[0].strip()

    text = re.sub(r'\s+', ' ', text).strip(' -–—|/：:')
    cleaned = clean_title(text, config)
    return cleaned or None


def nearest_container(anchor: Any) -> Optional[Any]:
    node = anchor
    while node is not None:
        name = getattr(node, 'name', None)
        if name in {'tr', 'li', 'article', 'section'}:
            return node
        if name == 'div':
            txt = normalize_text(node.get_text(' ', strip=True))
            classes = ' '.join(node.get('class', [])) if hasattr(node, 'get') else ''
            if txt and txt not in {'下載', 'download'}:
                if any(key in classes for key in ['media', 'well', 'entry', 'post', 'content', 'item', 'card']):
                    return node
                if len(txt) > 20:
                    return node
        node = node.parent
    return None


def infer_listing_title(anchor: Any, page_soup: BeautifulSoup, config: Dict[str, Any]) -> Optional[str]:
    """從「這一條 PDF 所在列」推標題。

    身份必須係 (本列 PDF ↔ 本列標題欄)。唔可以：
      - 用成頁 title_selector（會偷隔壁通告）
      - 標題欄被濾走之後改用同行「單位/支部」或整列拼接
    標題欄失敗就回 None，等 make_asset_record 用檔名，唔好張冠李戴。
    """
    raw_candidates: List[str] = []

    # 1. anchor 自身文字（好多區下載格只有「(pdf格式)」，稍後會被濾走）
    raw_candidates.append(anchor.get_text(' ', strip=True) or '')
    if anchor.get('title'):
        raw_candidates.append(anchor.get('title'))
    if anchor.get('aria-label'):
        raw_candidates.append(anchor.get('aria-label'))

    container = nearest_container(anchor)
    title_selector = config.get('title_selector')

    # 有指定標題欄、而且本列真係揀到格子：只准用嗰一欄。
    scoped_to_title_column = False

    if container is not None and getattr(container, 'name', None) == 'tr':
        if title_selector:
            try:
                nodes = container.select(title_selector)
            except Exception:
                nodes = []
            if nodes:
                scoped_to_title_column = True
                for node in nodes:
                    raw_candidates.append(node.get_text(' ', strip=True) or '')
        if not scoped_to_title_column:
            # 無標題欄選擇器（或選擇器對呢列唔生效）：先掃本列直屬格子。
            # recursive=False，避免巢狀表格把其他通告嘅格子撈入嚟。
            for cell in container.find_all(['td', 'th'], recursive=False):
                raw_candidates.append(cell.get_text(' ', strip=True) or '')

    # 非表格列：只睇鄰近容器內 title_selector，唔可以落到 page-level。
    elif container is not None and title_selector:
        try:
            nodes = container.select(title_selector)
        except Exception:
            nodes = []
        for node in nodes:
            # 2026-11-28：唔好偷隔壁連結嘅標題。港島南區 Google Sites 一個
            # 區塊有兩條 Drive 連結（「通告下載」主通告 + 「家長同意書 及 報名表」
            # 附件），title_selector 同 link_selector 一樣都係
            # a[href*="drive.google.com"]，container.select 會一次過揀晒兩條。
            # 「通告下載」係 generic 標題被濾走之後，舊版跌落去用第二條
            # （附件）嘅文字做主通告標題，令「漫遊孫中山史蹟徑」變成
            # 「家長同意書 及 報名表」。指向唔同 href 嘅 <a> 唔係呢條通告，
            # 一律跳過；跳過之後會落到下面整段容器文字，抽返「活動名稱」欄位。
            if getattr(node, 'name', None) == 'a' and node is not anchor:
                node_href = (node.get('href') or '').strip()
                anchor_href = (anchor.get('href') or '').strip()
                if node_href and anchor_href and node_href != anchor_href:
                    continue
            raw_candidates.append(node.get_text(' ', strip=True) or '')

    # 整段容器文字只係無標題欄時嘅最後補救；有標題欄就唔好拼埋日期/受眾欄。
    if container is not None and not scoped_to_title_column:
        raw_candidates.append(container.get_text(' ', strip=True) or '')

    seen = set()
    for cand in raw_candidates:
        cand = normalize_text(cand)
        if not cand or cand in seen:
            continue
        seen.add(cand)
        fixed = salvage_title_from_text(cand, config)
        if fixed:
            return fixed

    return None

def resolve_url(base_url: str, href: Optional[str]) -> Optional[str]:
    if not href:
        return None
    href = href.strip()
    if not href or href.startswith(("javascript:", "mailto:", "tel:", "#")):
        return None
    if href.startswith(("http://", "https://")):
        return href
    if href.startswith("//"):
        return "https:" + href
    return urljoin(base_url, href)


DOUBLE_PDF_SUFFIX_RE = re.compile(r"(?:\.pdf){2,}$", re.IGNORECASE)
_DOUBLE_PDF_PROBE_CACHE: Dict[str, str] = {}


def collapse_double_pdf_url(url: str) -> str:
    """把網址路徑尾端重複嘅 .pdf.pdf 收斂為單一 .pdf（保留原查詢參數同錨點）。"""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except Exception:
        return url
    if not DOUBLE_PDF_SUFFIX_RE.search(parsed.path or ""):
        return url
    new_path = DOUBLE_PDF_SUFFIX_RE.sub(".pdf", parsed.path)
    return urlunparse((parsed.scheme, parsed.netloc, new_path, parsed.params, parsed.query, parsed.fragment))


def normalize_known_double_pdf_url(url: str) -> str:
    """已知站方喺文章編輯器誤植重複 .pdf.pdf、而伺服器真檔只有單一 .pdf 嘅確定性修正。

    ⚠️ 唔可以盲目套用到全網所有網域：港島西區／筲箕灣區／大埔南區部分 WordPress
    uploads 當年真係以 `xxx.pdf.pdf` 檔名上載，直接改單一 `.pdf` 反而會 404。
    元朗西區 `/circular/` 係獨立靜態目錄（activity12/13/15-2026 連續三次文章連結
    錯寫成 `.pdf.pdf` 404，真檔一律係單一 `.pdf`），可離線確定性修正。
    其他網域若出現 `.pdf.pdf`，由 `repair_broken_double_pdf_url()` 先探測 404 再降級。
    """
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except Exception:
        return url
    host = (parsed.hostname or "").lower()
    if host in {"ylw-scout.org.hk", "www.ylw-scout.org.hk"} and (parsed.path or "").lower().startswith("/circular/"):
        return collapse_double_pdf_url(url)
    return url


def _probe_pdf_magic(url: str, verify_ssl: bool = True, timeout: int = 8) -> Tuple[Optional[int], bool]:
    """輕量探測首 5 bytes：回傳 (status_code, starts_with_pdf_magic)。網路失敗回 (None, False)。"""
    try:
        resp = SESSION.get(
            url,
            headers={"Range": "bytes=0-4"},
            verify=verify_ssl,
            timeout=timeout,
            stream=True,
            allow_redirects=True,
        )
        try:
            status = resp.status_code
            head = resp.raw.read(5, decode_content=True) if status in (200, 206) else b""
            return status, head.startswith(b"%PDF")
        finally:
            resp.close()
    except Exception:
        return None, False


def repair_broken_double_pdf_url(url: str, verify_ssl: bool = True) -> str:
    """若網址尾端有重複 `.pdf.pdf`：先試原網址（保護真檔名真係 `.pdf.pdf` 嘅舊檔），
    確定原網址 4xx/非 PDF 且單一 `.pdf` 回傳真 `%PDF` 時，先至自動修正為單一 `.pdf`。
    """
    if not url:
        return ""
    normalized = normalize_known_double_pdf_url(url)
    if normalized != url:
        return normalized
    collapsed = collapse_double_pdf_url(url)
    if collapsed == url:
        return url
    cached = _DOUBLE_PDF_PROBE_CACHE.get(url)
    if cached is not None:
        return cached
    orig_status, orig_is_pdf = _probe_pdf_magic(url, verify_ssl=verify_ssl)
    if orig_status is None or orig_is_pdf:
        _DOUBLE_PDF_PROBE_CACHE[url] = url
        return url
    if 400 <= orig_status < 500 or not orig_is_pdf:
        alt_status, alt_is_pdf = _probe_pdf_magic(collapsed, verify_ssl=verify_ssl)
        if alt_status in (200, 206) and alt_is_pdf:
            print(f"  🔧 修正錯位重複副檔名：{url} → {collapsed}")
            _DOUBLE_PDF_PROBE_CACHE[url] = collapsed
            return collapsed
    _DOUBLE_PDF_PROBE_CACHE[url] = url
    return url


def sanitize_url(url: str, sanitize_params: Optional[List[str]] = None) -> str:
    if not url:
        return ""

    url = normalize_known_double_pdf_url(url)

    # v5.6.20: 把 Google Drive open?id= 格式正規化為標準 /file/d/<id>/view
    # （深水埗東區 2026-27 新通告改用 drive.google.com/open?id=；正規化後
    # is_download_url / 去重 / enrich 下載全部自動生效）
    try:
        _p = urlparse(url)
        if _p.netloc.lower() == "drive.google.com" and _p.path.rstrip("/").split("/")[-1].lower() == "open":
            _qs = dict(parse_qsl(_p.query, keep_blank_values=True))
            if _qs.get("id"):
                url = f"{_p.scheme or 'https'}://drive.google.com/file/d/{_qs['id']}/view"
    except Exception:
        pass

    parsed = urlparse(url)
    strip_keys = {
        "v", "t", "ver", "timestamp", "authuser", "usp", "fbclid",
        "_", "nocache", "rand", "random"
    }
    for p in sanitize_params or []:
        p = (p or "").strip()
        if p.startswith("?"):
            strip_keys.add(p[1:].split("=", 1)[0].strip())

    path_lower = parsed.path.lower()
    if 'wpdmdl' in parsed.query and '/download/' not in path_lower and not path_lower.endswith(tuple(ext for ext in DOWNLOAD_EXTENSIONS)):
        strip_keys.add('wpdmdl')

    query_items = parse_qsl(parsed.query, keep_blank_values=True)
    cleaned_items = []
    for k, v in query_items:
        if k in strip_keys or k.startswith("utm_"):
            continue
        cleaned_items.append((k, v))

    query = urlencode(cleaned_items, doseq=True)
    cleaned = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, query, ""))
    return cleaned.rstrip("?&")


def url_path_ext(url: str) -> str:
    path = urlparse(url).path.lower()
    if "." not in path:
        return ""
    return "." + path.rsplit(".", 1)[-1]


def is_download_url(url: str) -> bool:
    if not url:
        return False
    lowered = url.lower()
    host = urlparse(lowered).netloc
    path = urlparse(lowered).path

    ext = url_path_ext(lowered)
    if ext in DOWNLOAD_EXTENSIONS:
        return True
    if ext in IGNORE_FILE_EXTENSIONS:
        return False

    if "drive.google.com" in host:
        if "/file/d/" in path or "/uc" in path or "export=download" in lowered:
            return True
    if "dropbox.com" in host and ("dl=1" in lowered or path.endswith(tuple(DOWNLOAD_EXTENSIONS))):
        return True
    if any(k in lowered for k in ["download=1", "download=", "/download/", "attachment_id="]):
        return True
    return False


def notice_detail_template_regex(config: Dict[str, Any]) -> Optional[re.Pattern]:
    """由 ``notice_detail_url_template``（例如 ``/notice/?nid={id}``）砌出配對用 regex。

    v5.6.24：用嚟認出 core.py 自己 fail-soft 寫低嘅「內頁 URL」placeholder。
    冇 template（大部分來源根本唔跟內頁）就回 None。
    """
    template = str(config.get("notice_detail_url_template") or "").strip()
    if not template:
        return None
    parts = template.split("{id}")
    if len(parts) == 1:
        return None  # 冇 {id} 就認唔出邊個 URL 係 placeholder，寧願唔認
    # {id} 要留住做 capture group，之後可以拎返個 id 去認「邊個真檔案係佢」
    pattern = r"(\d+)".join(re.escape(part) for part in parts)
    try:
        return re.compile(pattern)
    except re.error:
        return None


def _notice_detail_match(url: str, config: Dict[str, Any]):
    """個 URL 係唔係該來源嘅內頁 URL？係就回 regex match（group 1 = id），否則 None。"""
    template_re = notice_detail_template_regex(config)
    if template_re is None or not url:
        return None
    template = str(config.get("notice_detail_url_template") or "").strip()
    if template.lower().startswith(("http://", "https://")):
        candidate = url
    else:
        parsed = urlparse(url)
        candidate = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return template_re.fullmatch(candidate)


def is_notice_placeholder_url(url: str, config: Dict[str, Any]) -> bool:
    """係唔係「跟內頁攞唔到真檔案、fail-soft 寫低嘅內頁 URL」？

    例子：將軍澳區嘅 ``https://hkscout-tko.org/notice/?nid=207``
    （真檔案係 ``https://hkscout-tko.org/notice/2026/prog_207.pdf``）。

    分辨準則有兩個，兩者都要中：

    1. 個 URL 唔似可下載檔案（``is_download_url`` 為 False）；
    2. 個 URL 夾得到該來源 ``notice_detail_url_template`` 砌出嘅樣式
       （例如 ``/notice/?nid=<數字>``）。

    刻意唔用「凡係非下載 URL 就當 placeholder」呢種闊準則 ——
    ``allow_page_notice_fallback`` 嘅來源會視內頁通告為正式記錄，
    嗰啲 URL 係真資料，唔可以被當成 placeholder 掉走。
    """
    if not url or is_download_url(url):
        return False
    return _notice_detail_match(url, config) is not None


def is_article_candidate(url: str, root_url: str, text: str) -> bool:
    if not url or is_download_url(url):
        return False

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False

    if url_path_ext(url) in IGNORE_FILE_EXTENSIONS:
        return False

    root_host = urlparse(root_url).netloc.lower()
    host = parsed.netloc.lower()
    if host != root_host:
        return False

    if any(social in host for social in SOCIAL_HOST_PATTERNS):
        return False

    lowered_text = normalize_text(text).lower()
    if lowered_text and any(pattern in lowered_text for pattern in NAV_TEXT_PATTERNS):
        return False

    path = parsed.path.lower().strip()
    if path in {"", "/"}:
        return False

    return True


def broaden_selector(selector: Optional[str]) -> Optional[str]:
    if not selector:
        return selector
    replacements = [
        ("[href$='.pdf']", "[href]"),
        ('[href$=".pdf"]', "[href]"),
        ("[href*='.pdf']", "[href]"),
        ('[href*=".pdf"]', "[href]"),
        ("[href*='drive.google.com']", "[href]"),
        ('[href*="drive.google.com"]', "[href]"),
    ]
    out = selector
    for old, new in replacements:
        out = out.replace(old, new)
    return out


# 香港童軍各單位嘅通告，內容只會係中文（UTF-8 / Big5 / GB）或英文（ASCII / Latin-1）。
# 任何其他編碼（西里爾文、阿拉伯文、日韓文等）都只會係 charset_normalizer 誤判，
# 一律打回落 UTF-8，避免再出現「UTF-8 中文被當成 Cyrillic」嘅亂碼。
_ALLOWED_ENCODINGS = {
    # 中文
    "utf-8", "utf8", "utf_8",
    "big5", "cp950", "big5-hkscs", "big5hkscs",
    "gb2312", "gbk", "gb18030", "gb-2312",
    # 英文
    "ascii", "us-ascii",
    "latin-1", "latin1", "iso-8859-1", "iso8859-1",
    "cp1252", "windows-1252",
}


def _norm_encoding_name(name: str) -> str:
    return (name or "").strip().lower().replace("_", "-")


def _safe_encoding(name: str, fallback: str = "utf-8") -> str:
    """只接受中／英文編碼；其餘（Cyrillic 等誤判）一律回 fallback。"""
    return name if _norm_encoding_name(name) in _ALLOWED_ENCODINGS else fallback


def encoding_shield_response(resp: requests.Response, config: Dict[str, Any]) -> None:
    forced = (config.get("encoding") or '').strip().lower()
    apparent = (resp.apparent_encoding or '').strip().lower()
    if forced in {'big5', 'cp950'}:
        # 部分網站宣稱 big5 但實際用 utf-8，需要 apparent_encoding 校正；
        # 否則統一用 cp950（big5 超集，避免 big5 缺罕用字）。校正亦只限中／英文編碼。
        if apparent and _norm_encoding_name(apparent) in _ALLOWED_ENCODINGS and apparent not in {'big5', 'cp950'}:
            resp.encoding = apparent
        else:
            resp.encoding = 'cp950'
    elif forced:
        # 有明確指定 encoding（如 utf-8）就要信 config，唔好用 auto-detect 覆蓋。
        resp.encoding = forced
    else:
        # 冇指定：auto-detect，但只接受中／英文編碼；
        # charset_normalizer 誤判成西里爾文（ptcp154/cp1251 等）時一律打回落 utf-8。
        resp.encoding = _safe_encoding(apparent, fallback='utf-8')


# ─── 指紋引擎 ──────────────────────────────────────────────
def compute_fingerprint(soup: BeautifulSoup, selector: str) -> str:
    try:
        elements = soup.select(selector)
        if not elements:
            body = soup.select_one("body")
            elements = [body] if body else []

        parts: List[str] = []
        for el in elements:
            anchors = el.select("a[href]")
            if anchors:
                for a in anchors:
                    href = normalize_text(a.get("href", ""))
                    text = normalize_text(a.get_text(" ", strip=True))
                    if href or text:
                        parts.append(f"{href}|{text}")
            else:
                parts.append(normalize_text(el.get_text(" ", strip=True)))

        combined = "|".join(parts)
        return hashlib.md5(combined.encode("utf-8", errors="ignore")).hexdigest()
    except Exception:
        return ""


# ─── 抓頁引擎 ──────────────────────────────────────────────
def _requests_get_once(url: str, config: Dict[str, Any], timeout: int) -> requests.Response:
    """單次 GET：先正常驗證 SSL，SSL 錯誤時降级 verify=False 再試。"""
    try:
        return SESSION.get(url, timeout=timeout, verify=config.get("verify_ssl", True))
    except requests.exceptions.SSLError:
        return SESSION.get(url, timeout=timeout, verify=False)


def fetch_requests(url: str, config: Dict[str, Any], timeout: int = 20) -> FetchResult:
    # v5.6.19: 網路層短暫斷線（ConnectionError/Timeout/SSL EOF）自動重試一次，
    # 避免單一短暫抖動直接把來源標成 error（2026-08-12 三個來源同時誤報的教訓）。
    last_exc: Optional[Exception] = None
    for attempt in (1, 2):
        try:
            resp = _requests_get_once(url, config, timeout)
            encoding_shield_response(resp, config)
            return FetchResult(url=resp.url, html=resp.text, engine="requests", status_code=resp.status_code)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            last_exc = e
        except Exception as e:
            raise e
        if attempt == 1:
            time.sleep(2.0)
    raise last_exc


def fetch_with_playwright(name: str, config: Dict[str, Any], url: Optional[str] = None) -> Optional[FetchResult]:
    if not _playwright_available:
        print(f"  [{name}] ⚠️ Playwright 未安裝 (pip install playwright && playwright install chromium)")
        return None

    browser = get_browser()
    if not browser:
        return None

    target_url = url or config["url"]
    wait_strategy = config.get("wait_strategy", "networkidle")
    wait_selector = config.get("wait_selector", "")
    wait_timeout = int(config.get("wait_timeout", 60000))  # 增加超時到 60 秒

    page = None
    try:
        # 使用更真實的瀏覽器上下文
        context = browser.contexts[0] if browser.contexts else browser.new_context(
            ignore_https_errors=True,
            extra_http_headers={
                "Accept-Language": "zh-HK,zh-TW;q=0.9,zh;q=0.8,en;q=0.7",
            }
        )
        
        # 隨機化 viewport（像真實用戶）
        viewport_width = 1920
        viewport_height = 1080
        
        page = context.new_page()
        page.set_default_timeout(60000)  # 增加到 60 秒超時
        
        # 模擬真實瀏覽器頭
        page.set_extra_http_headers({
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "zh-HK,zh-TW;q=0.9,zh;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate, br",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        })
        
        print(f"  [{name}] 🎭 嘗試 Playwright ({target_url[:60]}...)")
        
        page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
        
        # 隨機等待（像真實用戶）
        import random
        page.wait_for_timeout(random.uniform(1000, 3000))
        
        if wait_strategy == "selector" and wait_selector:
            page.wait_for_selector(wait_selector, state="attached", timeout=wait_timeout)
            page.wait_for_timeout(random.uniform(500, 1500))
        else:
            # networkidle 只係「網絡靜咗」嘅訊號。AJAX 比 wait_timeout 更慢嘅話，
            # 以前會直接拋錯丟掉已經 render 到嘅 DOM；而家照用，交由下面
            # wait_selector 判斷「內容到底出咗未」。
            try:
                page.wait_for_load_state("networkidle", timeout=wait_timeout)
            except Exception:
                print(f"  [{name}] ⚠️ networkidle 等唔到（{wait_timeout}s），照用目前 DOM")
            # 再等待一下（像真實用戶在看頁面）
            page.wait_for_timeout(random.uniform(1000, 2000))

        # `wait_selector` 係「呢一頁一定要見到嘅元素」。見唔到就當 render 失敗，
        # 回 None（來源標 error、下輪重試），唔好把空殼嘅指紋寫入 fingerprints
        # —— 九龍城區 2026-09-26 之後靜靜咁漏通告就係咁嚟。
        if wait_selector and wait_strategy != "selector":
            try:
                page.wait_for_selector(wait_selector, state="attached", timeout=wait_timeout)
                page.wait_for_timeout(random.uniform(300, 800))
            except Exception:
                print(f"  [{name}] ⚠️ 等唔到 wait_selector ({wait_selector})，當 render 失敗")
                return None

        # 額外處理動態/重JS網站 (Google Sites, Wix, klcscout 等)：滾動載入更多內容 + 額外等待
        try:
            import random
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(random.uniform(1000, 2500))
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(random.uniform(500, 1500))
            lowered = target_url.lower()
            if "google" in lowered or "sites.google" in lowered or "wix" in lowered or "klcscout" in lowered:
                page.wait_for_timeout(random.uniform(2000, 6000))  # heavy sites extra time
                # 嘗試再滾一次
                page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.7)")
                page.wait_for_timeout(random.uniform(800, 2000))
        except Exception:
            pass

        html = page.content()
        print(f"  [{name}] 🎭 Playwright 成功，HTML 長度: {len(html)}")

        return FetchResult(url=page.url, html=html, engine="playwright", status_code=200)
    except Exception as e:
        print(f"  [{name}] ⚠️ Playwright: {type(e).__name__}: {e}")
        return None
    finally:
        if page:
            try:
                page.close()
            except Exception:
                pass


def has_useful_candidates(soup: BeautifulSoup, config: Dict[str, Any]) -> bool:
    selectors = [
        broaden_selector(config.get("link_selector")),
        broaden_selector(config.get("title_selector")),
        config.get("fingerprint_selector"),
    ]
    for sel in selectors:
        if not sel:
            continue
        try:
            if soup.select(sel):
                return True
        except Exception:
            continue
    return bool(soup.select("a[href]"))


def fetch_page(url: str, config: Dict[str, Any], force_playwright: bool = False) -> Optional[FetchResult]:
    use_playwright = force_playwright or config.get('use_playwright', False)
    result = None
    try:
        result = fetch_requests(url, config, timeout=30)
        if result.status_code == 200:
            soup = BeautifulSoup(result.html, 'html.parser')
            if has_useful_candidates(soup, config):
                return result
        else:
            result = None
    except Exception:
        result = None

    if use_playwright:
        pw_result = fetch_with_playwright('subpage', config, url=url)
        if pw_result is None:
            return None
        return pw_result
    return result

def _wp_api_fallback(name: str, config: Dict[str, Any]) -> Optional[FetchResult]:
    """v5.6.20: WP API 被擋/超時時，改抓 fallback_urls 指定嘅 HTML 通告頁，
    返回後照常行通用抽取流程。全部 fallback 都失敗先回傳 None。"""
    for fb_url in config.get("fallback_urls") or []:
        try:
            result = fetch_page(fb_url, config)
        except Exception as e:
            print(f"  [{name}] ⚠️ fallback 抓取異常: {type(e).__name__}: {e}")
            result = None
        if result is not None:
            print(f"  [{name}] ⚠️ WP API 失敗，改用 fallback 頁: {fb_url}")
            return result
    return None


def fetch_main_page(name: str, config: Dict[str, Any]) -> Optional[FetchResult]:
    url = config.get("url", "")
    use_playwright = config.get("use_playwright", False)
    result: Optional[FetchResult] = None

    # --- Google Sites + Drive folderview Injection (旺角區等：通告放喺 Drive 資料夾) ---
    if config.get("type") == "gsites_folders":
        import requests as _rq, re as _re
        print(f"[{name}] === 抓取 Google Sites Drive 資料夾 ===")
        try:
            r = _rq.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            r.encoding = 'utf-8'  # Google Sites 一定係 UTF-8，唔好畀 auto-detect 誤判
            page_html = r.text
        except Exception as e:
            print(f"[{name}] ⚠️ gsites_folders 失敗: {e}，fall through")
        # v5.6.15: 成功已在上面 return，失敗 fall through 到通用路徑

        # v5.6.22: 舊式（2015 年前建立）嘅 Drive 資料夾除咗 id 仲要帶 resourcekey，
        # 否則 embeddedfolderview 會回 500。原本淨係捉 id、將 resourcekey 丟棄，
        # 導致旺角區「深資童軍」同「區會/其他文件」兩個資料夾長期抽唔到嘢。
        # 改為連 resourcekey 一齊捉（capture group 2，冇就係 None）。
        folder_keys: Dict[str, str] = {}

        def _remember(fid: str, rkey: Optional[str]) -> None:
            # 同一個 id 若曾帶 resourcekey，優先保留有 key 嗰個
            if fid not in folder_keys or (rkey and not folder_keys[fid]):
                folder_keys[fid] = rkey or ""

        for fid, rkey in _re.findall(
            r"(?:drive|docs)\.google\.com/(?:embedded)?folderview\?id=([\w-]+)"
            r"(?:&(?:amp;)?resourcekey=([\w-]+))?", page_html
        ):
            _remember(fid, rkey)
        for fid, rkey in _re.findall(
            r"drive\.google\.com/drive/folders/([\w-]+)"
            r"(?:\?(?:amp;)?resourcekey=([\w-]+))?", page_html
        ):
            _remember(fid, rkey)

        n_with_key = sum(1 for v in folder_keys.values() if v)
        print(f"[{name}] 發現 {len(folder_keys)} 個 Drive 資料夾（其中 {n_with_key} 個帶 resourcekey）")

        mock_html = "<html><body>"
        count = 0
        seen = set()
        for fid, rkey in folder_keys.items():
            folder_url = f"https://drive.google.com/embeddedfolderview?id={fid}"
            if rkey:
                folder_url += f"&resourcekey={rkey}"
            try:
                fr = _rq.get(f"{folder_url}#list",
                             timeout=30, headers={"User-Agent": "Mozilla/5.0"})
                if fr.status_code != 200:
                    print(f"[{name}] ⚠️ 資料夾 {fid} 回傳 {fr.status_code}"
                          f"{'（缺 resourcekey？）' if not rkey else ''}")
                    continue
                fr.encoding = 'utf-8'  # Drive embeddedfolderview 一定係 UTF-8
                fsoup = BeautifulSoup(fr.text, "html.parser")
            except Exception:
                continue
            for entry in fsoup.select(".flip-entry"):
                a = entry.find("a", href=True)
                if not a:
                    continue
                m = _re.search(r"/file/d/([\w-]+)", a.get("href", ""))
                href = f"https://drive.google.com/file/d/{m.group(1)}/view" if m else a["href"]
                if href in seen:
                    continue
                seen.add(href)
                tnode = entry.select_one(".flip-entry-title")
                title = (tnode.get_text(strip=True) if tnode else a.get_text(strip=True)) or f"{name}通告"
                mock_html += f'<a href="{href}">{title}</a><br/>'
                count += 1
                print(f"[{name}] 找到通告 → {title} → {href}")
        mock_html += "</body></html>"
        print(f"[{name}] 完成！共 {count} 個 Drive 通告")
        return FetchResult(url=url, html=mock_html, engine="requests", status_code=200)
    # ---------------------------------

    # --- iframe Drive Injection (雙魚區等：通告以 Google Drive iframe 嵌入) ---
    # 注意：必須在通用 use_playwright 早退之前處理，否則會被攔截。
    if config.get("type") == "iframe_drive":
        import re
        print(f"[{name}] === 抓取 iframe Drive 嵌入頁 (Playwright render) ===")
        pw_result = fetch_with_playwright(name, config, url=url)
        if pw_result is None:
            print(f"[{name}] ⚠️ Playwright render 失敗，fall through")
            # v5.6.15: 成功在上面 return，失敗 fall through
        soup = BeautifulSoup(pw_result.html, "html.parser")
        BAD = ("日期", "費用", "集合", "報名", "截止", "下載", "申請",
               "地點", "時間", "資助", "名額", "備註", "查詢", "內容")
        iframes = [
            i for i in soup.find_all("iframe", src=True)
            if "drive.google" in i.get("src", "") or "docs.google" in i.get("src", "")
        ]
        mock_html = "<html><body>"
        count = 0
        seen = set()
        for i in iframes:
            src = i.get("src", "").strip()
            # iframe preview 連結 → 還原成可開啟的 Drive 檔案連結
            m = re.search(r"/file/d/([\w-]+)", src)
            href = f"https://drive.google.com/file/d/{m.group(1)}/view" if m else src
            if href in seen:
                continue
            seen.add(href)
            # 標題：向上找最近、長度合理、非欄位標籤開頭的文字
            title = None
            node = i
            for _ in range(60):
                node = node.find_previous()
                if node is None:
                    break
                if not getattr(node, "name", None):
                    continue
                t = node.get_text(" ", strip=True)
                if t and 5 <= len(t) <= 40 and not t.startswith(BAD) \
                        and "：" not in t and ":" not in t:
                    title = t
                    break
            if not title:
                title = f"{name}通告 {count + 1}"
            mock_html += f'<a href="{href}">{title}</a><br/>'
            count += 1
            print(f"[{name}] 找到通告 → {title} → {href}")
        mock_html += "</body></html>"
        print(f"[{name}] 完成！共 {count} 個 Drive 通告")
        # 用 render 後嘅完整頁做指紋，頁面一改即觸發更新
        return FetchResult(url=pw_result.url, html=mock_html, engine="playwright", status_code=200)
    # ---------------------------------

    # --- AJAX 片段 Injection（九龍城區等：列表由 jQuery 由 .php 片段載入）---
    #
    # 2026-10-30：九龍城區 /circular 一直只係一個空殼。殼入面嘅 inline JS 係
    #     $.get("https://www.klcscout.hk/cportal/getdata.php", function(data){
    #         $('.pt').replaceWith(data);
    #     });
    # 即係通告表格係第二次請求返嚟嘅 HTML 片段，注入去 .pt 度。
    # 只要 Chromium 慢／被擋／jQuery 未 ready，$('.pt') 就永遠係空，
    # 但頁面「成功」載入 → 指紋每次都係同一個殼 → process_source 當「無變動」跳過，
    # 結果 2026-09-26 之後嘅通告（例如 10-29「童軍露營訓練班 2027」）全部漏，
    # 而且唔會出現在 error_sources（靜靜咁壞）。
    # 片段本身係伺服器端 HTML，唔使 JS：直接抓佢再交返通用抽取流程即可。
    if config.get("type") == "ajax_fragment":
        fragment_url = config.get("fragment_url") or url
        print(f"[{name}] === 抓取 AJAX 片段: {fragment_url} ===")
        fragment = ""
        status_code = 0
        try:
            r = SESSION.get(
                fragment_url,
                timeout=int(config.get("fragment_timeout", 45)),
                verify=config.get("verify_ssl", True),
            )
            status_code = r.status_code
            r.encoding = (config.get("encoding") or "utf-8").strip()
            if r.status_code == 200:
                fragment = r.text or ""
            else:
                print(f"[{name}] ⚠️ 片段回傳 HTTP {r.status_code}")
        except Exception as e:
            print(f"[{name}] ⚠️ 片段抓取失敗: {type(e).__name__}: {e}")
        ready_selector = config.get("fragment_ready_selector") or "a[href]"
        if fragment:
            try:
                ready = BeautifulSoup(fragment, "html.parser").select(ready_selector)
            except Exception:
                ready = []
            if ready:
                print(f"[{name}] 片段長度 {len(fragment)}，命中 {len(ready)} 個 {ready_selector}")
                return FetchResult(
                    url=fragment_url,
                    html=f"<html><body>{fragment}</body></html>",
                    engine="requests",
                    status_code=status_code,
                )
            print(f"[{name}] ⚠️ 片段冇 {ready_selector}（可能改版），fall through")
        # 片段失效時照舊行 Playwright，唔會令來源直接死
    # ---------------------------------

    # 如果來源明確要求 Playwright，則直接使用（避免 requests 靜態 shell 誤判有內容導致跳過PW）
    if use_playwright:
        pw_result = fetch_with_playwright(name, config, url=url)
        if pw_result is None:
            return None
        return pw_result

    # --- Next.js RSC payload Injection (維多利亞城區 Firebase Hosting) ---
    if config.get("type") == "nextjs_rsc":
        import requests, json, re

        base = config.get("base_url") or re.match(r"https?://[^/]+", url).group(0)
        rsc_url = config.get("rsc_url") or url
        print(f"[{name}] === 抓取 Next.js RSC payload: {rsc_url} ===")
        try:
            r = requests.get(
                rsc_url,
                verify=config.get("verify_ssl", True),
                timeout=30,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "RSC": "1",
                },
            )
            print(f"[{name}] Status Code: {r.status_code}")
            if r.status_code != 200:
                return None
            r.encoding = 'utf-8'  # Next.js RSC payload 一定係 UTF-8
            t = r.text
        except Exception as e:
            print(f"[{name}] ⚠️ RSC 抓取失敗: {e}")
            return None

        # 逐個 "event":{...} 物件用括號配對切出，再 json.loads
        def _slice_objects(text: str):
            for m in re.finditer(r'"event":\s*\{', text):
                bstart = text.find("{", m.start() + len('"event":'))
                depth = 0
                i = bstart
                while i < len(text):
                    c = text[i]
                    if c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    elif c == '"':
                        i += 1
                        while i < len(text) and text[i] != '"':
                            if text[i] == "\\":
                                i += 1
                            i += 1
                    i += 1
                yield text[bstart:i + 1]

        def _localized(v):
            if isinstance(v, dict):
                return v.get("zh") or v.get("en") or next(iter(v.values()), "")
            return v or ""

        mock_html = "<html><body>"
        count = 0
        seen = set()
        for raw in _slice_objects(t):
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            title = (_localized(obj.get("title")) or "Unknown").strip()

            # 收集候選連結：actions[].href 內的 PDF 優先，其次 registrationUrl
            pdf_href = None
            other_href = None
            for a in (obj.get("actions") or []):
                h = (a.get("href") or "").strip()
                if not h:
                    continue
                full = h if h.startswith("http") else base + h
                if h.lower().endswith(".pdf"):
                    pdf_href = full
                elif other_href is None:
                    other_href = full
            reg = (obj.get("registrationUrl") or "").strip()
            if reg and not reg.startswith("http"):
                reg = base + reg

            href = pdf_href or other_href or reg
            if not href:
                # 無附件 fallback：指向該活動內頁
                slug = obj.get("slug", "")
                href = f"{base}/zh/events#{slug}" if slug else f"{base}/zh/events"

            if href in seen:
                continue
            seen.add(href)
            mock_html += f'<a href="{href}">{title}</a><br/>'
            count += 1
            print(f"[{name}] 找到通告 → {title} → {href}")

        mock_html += "</body></html>"
        print(f"[{name}] 完成！共 {count} 個通告")
        return FetchResult(url=url, html=mock_html, engine="requests", status_code=200)
    # ---------------------------------

    # --- WP API Injection ---
    if config.get("type") == "wordpress_api":
        import requests, json
        
        all_posts = []
        page = 1
        max_pages = 10
        
        print(f"[{name}] === 開始抓取 WordPress API ===")

        while page <= max_pages:
            paged_url = f"{url}&per_page=100&page={page}" if "?" in url else f"{url}?per_page=100&page={page}"

            # v5.6.20: 第一頁最多試 3 次（Cloudflare 對 datacenter IP 打 wp-json
            # 常短暫 403/503）；其餘頁一次。用 SESSION 帶完整瀏覽器標頭。
            r = None
            max_attempts = int(config.get("api_max_attempts", 3)) if page == 1 else 1
            for attempt in range(1, max_attempts + 1):
                try:
                    r = SESSION.get(paged_url, verify=config.get("verify_ssl", True), timeout=30)
                    print(f"[{name}] 第 {page} 頁 Status Code: {r.status_code} (attempt {attempt})")
                    if r.status_code == 200:
                        break
                    if r.status_code in (403, 429, 500, 502, 503, 504) and attempt < max_attempts:
                        time.sleep(2.0 * attempt + random.uniform(0.0, 1.5))
                        r = None
                        continue
                    break
                except Exception as e:
                    print(f"[{name}] 第 {page} 頁網路異常 (attempt {attempt}): {type(e).__name__}: {e}")
                    r = None
                    if attempt < max_attempts:
                        time.sleep(2.0 * attempt + random.uniform(0.0, 1.5))

            if r is None or r.status_code != 200:
                if page == 1:
                    # v5.6.20: API 連唔上唔再即死 — 先試 fallback_urls HTML 通告頁
                    fb_result = _wp_api_fallback(name, config)
                    if fb_result is not None:
                        return fb_result
                    return None # Trigger error if first page fails
                break

            try:
                r.encoding = 'utf-8'  # WordPress REST API JSON 一定係 UTF-8
                posts = r.json()
                print(f"[{name}] 第 {page} 頁 返回類型: {type(posts)}, 數量: {len(posts) if isinstance(posts, list) else '非 list'}")  # ← 重要診斷
            except Exception as e:
                print(f"[{name}] 第 {page} 頁 JSON 解析失敗: {e}")
                break

            if not isinstance(posts, list) or len(posts) == 0:
                print(f"[{name}] 第 {page} 頁沒有文章，停止")
                break

            all_posts.extend(posts)
            print(f"[{name}] ✅ 第 {page} 頁成功 | 本頁 {len(posts)} 筆 | 累計 {len(all_posts)} 筆")
            page += 1

        # ==================== PDF 提取 ====================
        mock_html = "<html><body>"
        pdf_count = 0
        link_count = 0

        for post in all_posts:
            title = post.get("title", {}).get("rendered", "Unknown").strip()
            date_str = post.get("date", "")[:10]
            content = post.get("content", {}).get("rendered", "")
            post_link = post.get("link", "")

            soup = BeautifulSoup(content, "html.parser")
            
            found_pdf = False
            verify_ssl = config.get("verify_ssl", True)
            for a in soup.find_all("a", href=True):
                href = resolve_url(post_link or url, a.get("href", "").strip()) or a.get("href", "").strip()
                if href and '.pdf' in href.lower():
                    href = repair_broken_double_pdf_url(
                        sanitize_url(href, config.get("url_sanitize", [])),
                        verify_ssl=verify_ssl,
                    )
                    display_text = title
                    link_text = a.get_text(strip=True)
                    if link_text and not is_generic_download_title(link_text):
                        if link_text.lower() not in title.lower():
                            display_text += f" - {link_text}"
                    
                    mock_html += f'<a href="{href}">{display_text}</a><br/>'
                    pdf_count += 1
                    found_pdf = True
                    print(f"[{name}] 找到 PDF → {display_text}")

            # ⚠️ 切勿喺 wordpress_api 退回掃描 <object>/<embed>/<iframe>：
            # 元朗西區等舊 WordPress 文章（2024–2025）部分只嵌 <object data="...pdf">
            # 而無 <a href>，若突然納入會令舊通告首次入庫並被蓋上今日 captured_date，
            # 衝上今日更新及區會頂部造成混亂（2026-11-16 教訓）。

            # v5.6.17: allow_page_notice_fallback - 無 PDF 文章用連結
            if not found_pdf and config.get("allow_page_notice_fallback") and post_link:
                mock_html += f'<a href="{post_link}">{title}</a><br/>'
                link_count += 1
                print(f"[{name}] 無PDF文章 → {title} (用文章連結)")

        mock_html += "</body></html>"
        
        print(f"[{name}] 完成！總文章 {len(all_posts)} 筆，PDF {pdf_count} 個，文章連結 {link_count} 個")
        return FetchResult(url=url, html=mock_html, engine="requests", status_code=200)
    # ---------------------------------


    # --- Contentful API Injection ---
    if config.get("type") == "contentful_api":
        import requests, json
        api_url = config.get("api_url")
        headers = config.get("api_headers", {})
        params = config.get("api_params", {})
        try:
            r = requests.get(api_url, params=params, headers=headers, timeout=15)
            if r.status_code != 200:
                print(f"  [{name}] ⚠️ Contentful API 回傳 {r.status_code}")
                return None
            r.encoding = 'utf-8'  # Contentful API JSON 一定係 UTF-8
            data = r.json()
            asset_map = {}
            for asset in data.get("includes", {}).get("Asset", []):
                try:
                    asset_id = asset["sys"]["id"]
                    file_url = asset["fields"]["file"]["url"]
                    if file_url.startswith("//"):
                        file_url = "https:" + file_url
                    asset_map[asset_id] = file_url
                except Exception:
                    pass
            mock_html = "<html><body>"
            for item in data.get("items", []):
                fields = item.get("fields", {})
                title = fields.get("title", "Unknown Title")
                attach = fields.get("attach")
                if attach and isinstance(attach, dict):
                    asset_id = attach.get("sys", {}).get("id")
                    file_url = asset_map.get(asset_id)
                    if file_url:
                        mock_html += f'<a href="{file_url}">{title}</a><br/>'
            mock_html += "</body></html>"
            return FetchResult(url=url, html=mock_html, engine="requests", status_code=200)
        except Exception as e:
            print(f"  [{name}] ⚠️ Contentful API 失敗: {e}")
            return None
    # ---------------------------------

    try:
        result = fetch_requests(url, config, timeout=30)
        if result.status_code != 200:
            print(f"  [{name}] ⚠️ HTTP 錯誤碼: {result.status_code}")
        else:
            soup = BeautifulSoup(result.html, "html.parser")
            if has_useful_candidates(soup, config):
                return result
            print(f"  [{name}] requests 結果太空，改用 Playwright")
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  [{name}] ⚠️ requests: {type(e).__name__}")

    # === 無條件嘗試 Playwright（HTTP錯誤/異常/結果空白時自動降級）===
    pw_result = fetch_with_playwright(name, config, url=url)
    if pw_result is None:
        return None # Playwright 也失敗才真正報錯
    return pw_result


# ─── 資產提取 ─────────────────────────────────────────────
def collect_anchor_nodes_by_selectors(soup: BeautifulSoup, selectors: List[str], config: Dict[str, Any]) -> List[Any]:
    anchors: List[Any] = []
    seen_pairs: Set[Tuple[str, str]] = set()

    for raw_sel in selectors:
        if not raw_sel:
            continue
        expanded_selectors = [raw_sel]
        broadened = broaden_selector(raw_sel)
        if broadened and broadened != raw_sel:
            expanded_selectors.append(broadened)

        for sel in expanded_selectors:
            try:
                nodes = soup.select(sel)
            except Exception:
                continue
            for node in nodes:
                anchor = node if getattr(node, "name", None) == "a" else node.find("a", href=True)
                if not anchor:
                    continue
                key = (anchor.get("href", ""), normalize_text(anchor.get_text(" ", strip=True)))
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                anchors.append(anchor)

    return anchors


def collect_anchor_nodes(soup: BeautifulSoup, config: Dict[str, Any]) -> List[Any]:
    selectors: List[str] = []
    for key in ["asset_link_selector", "detail_link_selector", "link_selector", "title_selector"]:
        raw = config.get(key)
        if raw:
            selectors.append(raw)

    anchors = collect_anchor_nodes_by_selectors(soup, selectors, config)
    if anchors:
        return anchors

    fp_selector = config.get("fingerprint_selector") or "body"
    try:
        blocks = soup.select(fp_selector)
    except Exception:
        blocks = []
    if not blocks:
        blocks = [soup]

    seen_pairs: Set[Tuple[str, str]] = set()
    for block in blocks:
        for anchor in block.select("a[href]"):
            key = (anchor.get("href", ""), normalize_text(anchor.get_text(" ", strip=True)))
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            anchors.append(anchor)
    return anchors


def should_follow_detail_pages(config: Dict[str, Any]) -> bool:
    if "follow_detail_pages" in config:
        return bool(config.get("follow_detail_pages"))
    return (config.get("type") or "") in ARTICLE_SOURCE_TYPES


def make_asset_record(url: str, title: Optional[str], config: Dict[str, Any]) -> Optional[Dict[str, str]]:
    # Circular records represent PDFs, not every downloadable attachment found on a
    # source page. Keep opaque download endpoints (e.g. WordPress wpdmdl) because
    # they often serve PDFs without a .pdf suffix, but never ingest known non-PDF
    # document/archive formats as circulars.
    if url_path_ext(url) in DOWNLOAD_EXTENSIONS - {".pdf"}:
        return None
    final_title = clean_title(title or "", config) if title else None
    if not final_title and title:
        final_title = salvage_title_from_text(title, config)
    if not final_title:
        final_title = fallback_title_from_url(url, config)
    if not final_title:
        return None
    return {"pdf_url": url, "title": final_title}


def extract_item_tag_labels(anchor: Any, config: Dict[str, Any]) -> List[str]:
    """選配 `tag_selector`：抓取站方為每個項目親手貼的分類標籤（例如支部）。

    背景：Scout System 小工具嘅標題未必有支部字眼（例如「密碼旗號」適用多个支部），
    可靠嘅支部資訊係站方貼喺每個工具上嘅標籤，所以要喺抓取時一併帶走。

    標籤元素可能喺連結之內，亦可能係連結嘅兄弟元素（同一張卡片入面），
    所以由 anchor 逐級向上搵（自己 → 父 → 祖父），搵到即止。
    只帶走文字；邊個文字係支部由下游 _scan_branch_tokens 辨認，
    唔係支部嘅標籤自然會被忽略，唔會亂配。
    """
    selector = str(config.get("tag_selector") or "").strip()
    if not selector or anchor is None:
        return []
    node: Any = anchor
    for _ in range(3):
        if node is None:
            break
        try:
            found = node.select(selector)
        except Exception:
            return []
        labels: List[str] = []
        for el in found:
            text = " ".join(el.get_text(" ", strip=True).split())
            if text and text not in labels:
                labels.append(text)
        if labels:
            return labels[:8]
        node = getattr(node, "parent", None)
    return []


# v5.6.24: <meta http-equiv="refresh" content="0; url=…"> 嘅目標 URL 部分。
# 唔用 split(";") —— 目標 URL 本身可以帶分號（例如 ?a=1;b=2），split 第一粒會斬爛。
META_REFRESH_URL_RE = re.compile(r"url\s*=\s*(.*)$", re.IGNORECASE | re.DOTALL)


def extract_meta_refresh_target(content: Optional[str]) -> str:
    """由 ``<meta http-equiv="refresh" content="...">`` 抽跳轉目標 URL。

    古典 HTML 自動跳轉嘅寫法五花八門，現場見過嘅有::

        content="0; url=https://hkscout-tko.org/notice/2026/prog_207.pdf"
        content="0;URL='https://example.org/a.pdf'"
        content="0;url=/notice/2026/prog_207.pdf"
        content="url=https://example.org/a.pdf"      # 冇分號嘅變體

    認唔出（例如 content 只得個秒數 ``"5"``）就回空字串，交由上游略過，
    唔會亂砌一個目標出嚟。呢個函數純字串處理，方便獨立測試。
    """
    text = str(content or "").strip()
    if not text:
        return ""
    match = META_REFRESH_URL_RE.search(text)
    if not match:
        return ""
    target = match.group(1).strip()
    # url='…' / url="…"，或者尾隨分號（url='…';）都要剝走；只剝頭尾，唔好整爛中間
    target = target.strip("'\"").strip()
    target = target.rstrip(";").strip()
    target = target.strip("'\"").strip()
    return target


def extract_detail_assets(soup: BeautifulSoup, detail_url: str, config: Dict[str, Any]) -> List[Dict[str, str]]:
    records: List[Dict[str, str]] = []
    seen: Set[str] = set()

    page_title = None
    h1 = soup.select_one("h1")
    if h1:
        page_title = clean_title(h1.get_text(" ", strip=True), config)
    if not page_title and soup.title:
        page_title = clean_title(soup.title.get_text(" ", strip=True), config)

    verify_ssl = config.get("verify_ssl", True)
    for a in soup.select("a[href]"):
        href = resolve_url(detail_url, a.get("href"))
        href = sanitize_url(href or "", config.get("url_sanitize", []))
        if not href or not is_download_url(href):
            continue
        href = repair_broken_double_pdf_url(href, verify_ssl=verify_ssl)
        if href in seen:
            continue
        seen.add(href)

        anchor_title = clean_title(a.get_text(" ", strip=True), config)
        effective_title = page_title if is_generic_download_title(anchor_title) else (anchor_title or page_title)
        record = make_asset_record(href, effective_title, config)
        if record:
            records.append(record)

    for selector in ["iframe[src]", "embed[src]", "object[data]"]:
        for node in soup.select(selector):
            href = node.get("src") or node.get("data")
            href = resolve_url(detail_url, href)
            href = sanitize_url(href or "", config.get("url_sanitize", []))
            if not href or not is_download_url(href):
                continue
            href = repair_broken_double_pdf_url(href, verify_ssl=verify_ssl)
            if href in seen:
                continue
            seen.add(href)
            record = make_asset_record(href, page_title, config)
            if record:
                records.append(record)

    # v5.6.24: 支援 <meta http-equiv="refresh" content="..."> 古典自動跳轉至真 PDF。
    # 將軍澳區嘅內頁（/notice/?nid=207）<body> 係完全空嘅 —— 冇 <a>、冇 <iframe>，
    # 只有 <meta http-equiv="refresh" content="0; url=https://hkscout-tko.org/notice/2026/prog_207.pdf">。
    # 冇呢一段，extract_detail_assets 會回空 → fetch_detail_page 當「內頁攞唔到」，
    # 結果 fail-soft 保留 /notice/?nid=207 當成 PDF 網址寫入 cache.json，
    # 而 enrich.py 只肯處理 .pdf 結尾嘅網址 → enrich.json 永遠冇將軍澳區嘅資料。
    for meta in soup.find_all("meta"):
        if str(meta.get("http-equiv") or "").strip().lower() != "refresh":
            continue
        target = extract_meta_refresh_target(meta.get("content"))
        if not target:
            continue
        href = resolve_url(detail_url, target)
        href = sanitize_url(href or "", config.get("url_sanitize", []))
        if not href or not is_download_url(href):
            continue
        href = repair_broken_double_pdf_url(href, verify_ssl=verify_ssl)
        if href in seen:
            continue
        seen.add(href)
        record = make_asset_record(href, page_title, config)
        if record:
            records.append(record)

    if not records and config.get("allow_page_notice_fallback"):
        fallback_title = page_title or clean_title(soup.get_text(' ', strip=True), config)
        if fallback_title:
            records.append({
                "pdf_url": sanitize_url(detail_url, config.get("url_sanitize", [])),
                "title": fallback_title,
            })

    return records


def fetch_detail_page(name: str, detail_url: str, config: Dict[str, Any]) -> Optional[FetchResult]:
    use_playwright = config.get("use_playwright", False)
    try:
        result = fetch_requests(detail_url, config, timeout=12)
        if result.status_code == 200:
            soup = BeautifulSoup(result.html, "html.parser")
            if extract_detail_assets(soup, result.url, config):
                return result
            if config.get('allow_page_notice_fallback'):
                if soup.find('h1') or soup.find('title') or soup.get_text(' ', strip=True):
                    return result
    except Exception:
        pass

    if use_playwright:
        pw_result = fetch_with_playwright(name, config, url=detail_url)
        if pw_result is None:
            return None
        return pw_result
    return None




def slugify_fragment(text: str) -> str:
    text = normalize_text(text).lower()
    text = re.sub(r'[^\w一-鿿]+', '-', text)
    return text.strip('-')[:80] or 'notice'


# ─── 通告卡解析（下載掣係 JS span，唔係 <a href>）─────────────
NOTICE_CARD_CODE_COL_RE = re.compile(r'^\d{2}-\d{4}$')
NOTICE_CARD_DEADLINE_RE = re.compile(r'\((\d{4}-\d{2}-\d{2})\s*截止\)\s*$')
NOTICE_CARD_CODE_TAIL_RE = re.compile(r'\((\d{2}-\d{4})\)\s*$')

def parse_notice_card_blocks(
    name: str,
    soup: BeautifulSoup,
    page_url: str,
    config: Dict[str, Any],
    max_detail_pages: int = 0,
) -> List[Dict[str, str]]:
    """結構化解析「通告卡」：連結靠 JS 而唔係 anchor 嘅來源（將軍澳區）。

    hkscout-tko.org/notice.php 每個通告嘅真實 DOM（2026-09-19 用 W3C validator
    showsource 攞到嘅 verbatim 結構）：

        <div class="divlink">
          <div class="form-group">
            <div class="col-md-2 … div_expired">06-2026</div>              ← 通告編號
            <div class="col-md-5 … div_expired">第25屆區務委員會就職典禮…</div> ← 標題
            <div class="col-md-2 … div_expired">
              <span class="pdfImg" data-id="206" title="下載">…</span>       ← JS 跳 /notice/?nid=206
              <span class="whatsappImg" data-id="206"
                    data-title="第25屆… (2026-07-16截止)">…</span>            ← 原截止日
              <span class="fbImg" data-id="206"
                    data-title="第25屆…(06-2026)">…</span>                    ← 編號
            </div>
            <div class="col-md-3 … div_expired">
              <span class="span_expired">已截止</span>                        ← 或 span_deadline
            </div>
          </div>
        </div>

    成張卡一個 anchor 都冇，於是舊路徑有三个後果：
      * `asset_link_selector: "a[href]"` 完全睇唔到 → 30 筆通告 0 個附件；
      * regex-over-text 只可以砌假 URL `notice.php#slug`，而頁面只有 #top 同 8 個
        分類 anchor（#spec/#adm/#all/#gs/#cs/#sc/#vs/#rs）→ 㩒「開啟附件」永遠彈返列表頂；
      * 畫面色水變「已截止」之後可見嘅截止日就冇咗 —— 但 `whatsappImg[data-title]`
        仲留住原截止日，所以過期通告嘅 deadline 一樣可以還原。

    呢度改成：data-id → 真內頁 URL；data-title → 還原截止日／編號；再跟內頁攞真 PDF。
    內頁攞唔到（例如站方 block 緊抓取端 IP）就 fail-soft 保留 `/notice/?nid=`，
    仍然好過假 anchor。標題格式同舊路徑完全一致，唔影響下游 notify / UI。
    """
    card_selector = str(config.get("notice_card_selector") or "").strip()
    if not card_selector:
        return []
    id_selector = str(config.get("notice_id_selector") or "[data-id]").strip()
    id_attr = str(config.get("notice_id_attr") or "data-id").strip()
    share_selector = str(config.get("notice_share_selector") or "[data-title]").strip()
    template = str(config.get("notice_detail_url_template") or "").strip()

    try:
        containers = soup.select(card_selector)
    except Exception:
        containers = []

    results: List[Dict[str, str]] = []
    pending: List[Tuple[Dict[str, str], str]] = []  # (record, 內頁 URL)，之後跟入去攞 PDF
    seen: Set[str] = set()

    for container in containers:
        # ── 1. data-id（PDF 掣優先，其次任何帶 data-id 嘅 share 掣）──
        nid = ""
        try:
            id_el = container.select_one(id_selector)
        except Exception:
            id_el = None
        if id_el is not None:
            nid = normalize_text(str(id_el.get(id_attr) or ""))

        # ── 2. 分類標題（同舊路徑一樣由 h5/h4/h3 攞）──
        heading = ""
        prev = container.find_previous(["h5", "h4", "h3"])
        if prev is not None:
            heading = normalize_text(prev.get_text(" ", strip=True))

        # ── 3. 編號 + 標題：逐欄讀，跳過按鈕欄同期限欄 ──
        code = ""
        title = ""
        try:
            columns = container.find_all("div", recursive=False)
        except Exception:
            columns = []
        for col in columns:
            text = normalize_text(col.get_text(" ", strip=True))
            if not code and NOTICE_CARD_CODE_COL_RE.match(text or ""):
                code = text
                continue
            if col.select_one(id_selector) or col.select_one("span.span_expired, span.span_deadline"):
                continue
            if text and not title:
                title = text

        # ── 4. 截止日：data-title 係唯一過期後仲存在嘅來源 ──
        deadline = ""
        share_title = ""
        try:
            share = container.select_one(share_selector)
        except Exception:
            share = None
        if share is not None:
            raw = normalize_text(str(share.get("data-title") or ""))
            m = NOTICE_CARD_DEADLINE_RE.search(raw)
            if m:
                deadline = m.group(1)
                share_title = normalize_text(raw[: m.start()])
            else:
                share_title = raw
            if not nid:
                nid = normalize_text(str(share.get(id_attr) or ""))
        if not title:
            title = share_title
        if not code:
            try:
                fb = container.select_one("span.fbImg[data-title]")
            except Exception:
                fb = None
            if fb is not None:
                m2 = NOTICE_CARD_CODE_TAIL_RE.search(normalize_text(str(fb.get("data-title") or "")))
                if m2:
                    code = m2.group(1)
        if not deadline:
            try:
                visible = container.select_one("span.span_deadline")
            except Exception:
                visible = None
            if visible is not None:
                m3 = re.search(r"(\d{4}-\d{2}-\d{2})", visible.get_text(" ", strip=True) or "")
                if m3:
                    deadline = m3.group(1)

        if not title:
            continue

        # ── 5. 標題格式：同 parse_text_notice_blocks 一模一樣 ──
        full_title = f"{heading} - {title}" if heading and heading not in title else title
        full_title = clean_title(full_title, config) or salvage_title_from_text(full_title, config) or title
        if not full_title:
            continue
        subtitle = f"{code} {full_title}".strip()
        if deadline:
            subtitle += f" (截止: {deadline})"

        # ── 6. 真 URL：/notice/?nid=<data-id>；冇 id 先退回舊假 fragment ──
        detail_url = ""
        if nid and template:
            detail_url = resolve_url(page_url, template.format(id=nid)) or ""
            detail_url = sanitize_url(detail_url, config.get("url_sanitize", []))
        if not detail_url:
            detail_url = page_url + "#" + slugify_fragment((heading + "-" + code + "-" + title).strip("-"))
        if detail_url in seen:
            continue
        seen.add(detail_url)

        record = {"pdf_url": detail_url, "title": subtitle}
        results.append(record)
        if nid and detail_url.startswith("http") and "#" not in detail_url:
            pending.append((record, detail_url))

    # ── 7. 跟內頁攞真 PDF（fail-soft：攞唔到就保留內頁 URL）──
    limit = int(config.get("notice_detail_max_pages") or config.get("detail_max_pages") or max_detail_pages or 0)
    if pending and limit > 0:
        fetched = 0
        for idx, (record, detail_url) in enumerate(pending):
            if fetched >= limit:
                break
            fetched += 1
            if idx:
                time.sleep(random.uniform(1.5, 4.0))  # 同來源之間一樣嘅防封間隔
            detail = fetch_detail_page(name, detail_url, config)
            if not detail:
                # 跟唔到就保留內頁 URL（fail-soft）。今次見到乜就記乜：
                # 同一張卡下次跟到真檔案，就係另一條 URL、另一筆記錄，
                # 兩筆都留住 —— 我哋要嘅係「全」，唔係整齊。
                continue
            try:
                detail_soup = BeautifulSoup(detail.html, "html.parser")
            except Exception:
                continue
            for dr in extract_detail_assets(detail_soup, detail.url, config):
                pdf = dr.get("pdf_url") or ""
                if pdf and is_download_url(pdf):
                    record["pdf_url"] = pdf
                    break
        if fetched:
            print(f"  [{name}] 🔗 通告卡內頁跟進 {fetched}/{len(pending)} 個（上限 {limit}）")

    # 兩張卡跟到同一份檔案（例如區會把同一份通告貼喺兩個分類）就保留第一張，
    # 避免下游同一個 (source_site, pdf_url) key 出現兩次。
    deduped: List[Dict[str, str]] = []
    seen_urls: Set[str] = set()
    for record in results:
        url = record.get("pdf_url") or ""
        if url in seen_urls:
            print(f"  [{name}] ⚠️ 兩張通告卡指向同一個檔案，已略過重複: {record.get('title', '')[:50]}")
            continue
        seen_urls.add(url)
        deduped.append(record)
    return deduped


def parse_text_notice_blocks(
    soup: BeautifulSoup,
    page_url: str,
    config: Dict[str, Any],
    name: str = "",
    max_detail_pages: int = 0,
) -> List[Dict[str, str]]:
    # v5.6.23: 有 notice_card_selector 就先行結構化解析（將軍澳區式 JS 下載掣）。
    # 解析到嘢就用佢；一個都解析唔到（例如站方再改版）就自動回落去下面嘅
    # regex-over-text 舊路徑，唔會因為新 code 而由「有資料」變「零資料」。
    if config.get("notice_card_selector"):
        cards = parse_notice_card_blocks(name, soup, page_url, config, max_detail_pages)
        if cards:
            return cards
        print(f"  [{name}] ⚠️ notice_card 解析到 0 個通告，回落去 regex text_notice 路徑")

    results: List[Dict[str, str]] = []
    selectors = config.get('text_notice_selector') or []
    if isinstance(selectors, str):
        selectors = [selectors]
    notice_pattern = config.get('text_notice_pattern') or r'(?P<code>\d{2}-\d{4})\s+(?P<title>.+?)\s+(?:截止[:：]\s*(?P<deadline>\d{4}-\d{2}-\d{2})|已截止)'
    seen: Set[str] = set()

    for sel in selectors:
        try:
            containers = soup.select(sel)
        except Exception:
            containers = []
        for container in containers:
            heading = ''
            prev = container.find_previous(['h5','h4','h3'])
            if prev:
                heading = normalize_text(prev.get_text(' ', strip=True))
            text_blob = normalize_text(container.get_text(' ', strip=True))
            for m in re.finditer(notice_pattern, text_blob):
                code = normalize_text(m.groupdict().get('code') or '')
                title = normalize_text(m.groupdict().get('title') or '')
                deadline = normalize_text(m.groupdict().get('deadline') or '')
                full_title = f"{heading} - {title}" if heading and heading not in title else title
                full_title = clean_title(full_title, config) or salvage_title_from_text(full_title, config) or title
                if not full_title:
                    continue
                pseudo = page_url + '#' + slugify_fragment((heading + '-' + code + '-' + title).strip('-'))
                if pseudo in seen:
                    continue
                seen.add(pseudo)
                subtitle = f"{code} {full_title}".strip()
                if deadline:
                    subtitle += f" (截止: {deadline})"
                results.append({'pdf_url': pseudo, 'title': subtitle})
    return results

def extract_assets_from_listing(
    name: str,
    soup: BeautifulSoup,
    page_url: str,
    config: Dict[str, Any],
    max_detail_pages: int,
) -> List[Dict[str, str]]:
    # Explicit authoritative notice links: keep the listing row's identity,
    # even when the endpoint streams a PDF or its page has shared resources.
    if config.get("notice_link_selector"):
        records = []
        seen = set()
        pattern = config.get("notice_url_pattern", r"(?!)")
        for anchor in soup.select(config["notice_link_selector"]):
            url = sanitize_url(resolve_url(page_url, anchor.get("href")) or "", config.get("url_sanitize", []))
            if not re.fullmatch(pattern, url) or url in seen:
                continue
            record = make_asset_record(url, infer_listing_title(anchor, soup, config), config)
            if record:
                seen.add(url)
                records.append(record)
        return records

    assets: List[Dict[str, str]] = []
    detail_candidates: List[str] = []
    seen_assets: Set[str] = set()
    seen_details: Set[str] = set()

    asset_selectors = [config.get("asset_link_selector") or config.get("link_selector") or "a[href]"]
    detail_selectors = []
    if should_follow_detail_pages(config):
        detail_selectors = [
            config.get("detail_link_selector") or config.get("title_selector") or config.get("link_selector") or "a[href]"
        ]

    asset_anchors = collect_anchor_nodes_by_selectors(soup, [s for s in asset_selectors if s], config)
    detail_anchors = collect_anchor_nodes_by_selectors(soup, [s for s in detail_selectors if s], config)
    if should_follow_detail_pages(config) and not detail_anchors:
        detail_anchors = list(asset_anchors)

    accept_all = bool(config.get("accept_all_links"))
    verify_ssl = config.get("verify_ssl", True)
    for a in asset_anchors:
        href = resolve_url(page_url, a.get("href"))
        href = sanitize_url(href or "", config.get("url_sanitize", []))
        if not href:
            continue
        # accept_all_links: 此來源已在上游(如 nextjs_rsc)精準篩選好連結，
        # 不需再經 is_download_url 過濾，避免漏掉報名表單/內頁等合法通告。
        if not accept_all and not is_download_url(href):
            continue
        href = repair_broken_double_pdf_url(href, verify_ssl=verify_ssl)
        if href in seen_assets:
            continue
        raw_text = a.get_text(" ", strip=True) or a.get("title") or a.get("aria-label") or ""
        inferred_title = infer_listing_title(a, soup, config) or raw_text
        record = make_asset_record(href, inferred_title, config)
        if not record:
            continue
        tags = extract_item_tag_labels(a, config)
        if tags:
            record["tags"] = tags
        seen_assets.add(href)
        assets.append(record)

    for a in detail_anchors:
        href = resolve_url(page_url, a.get("href"))
        href = sanitize_url(href or "", config.get("url_sanitize", []))
        if not href or href in seen_details:
            continue
        raw_text = a.get_text(" ", strip=True) or a.get("title") or a.get("aria-label") or ""
        if is_article_candidate(href, config.get("url", page_url), raw_text):
            seen_details.add(href)
            detail_candidates.append(href)
        elif is_download_url(href):
            href = repair_broken_double_pdf_url(href, verify_ssl=verify_ssl)
            if href not in seen_assets:
                inferred_title = infer_listing_title(a, soup, config) or raw_text
                record = make_asset_record(href, inferred_title, config)
                if record:
                    tags = extract_item_tag_labels(a, config)
                    if tags:
                        record["tags"] = tags
                    seen_assets.add(href)
                    assets.append(record)

    if not asset_anchors and not detail_anchors:
        for a in collect_anchor_nodes(soup, config):
            href = resolve_url(page_url, a.get("href"))
            href = sanitize_url(href or "", config.get("url_sanitize", []))
            if not href:
                continue
            raw_text = a.get_text(" ", strip=True) or a.get("title") or a.get("aria-label") or ""
            if is_download_url(href):
                href = repair_broken_double_pdf_url(href, verify_ssl=verify_ssl)
                if href in seen_assets:
                    continue
                inferred_title = infer_listing_title(a, soup, config) or raw_text
                record = make_asset_record(href, inferred_title, config)
                if record:
                    tags = extract_item_tag_labels(a, config)
                    if tags:
                        record["tags"] = tags
                    seen_assets.add(href)
                    assets.append(record)
            elif should_follow_detail_pages(config) and is_article_candidate(href, config.get("url", page_url), raw_text):
                if href not in seen_details:
                    seen_details.add(href)
                    detail_candidates.append(href)

    if not assets and (config.get('text_notice_selector') or config.get('notice_card_selector')):
        assets.extend(parse_text_notice_blocks(soup, page_url, config, name=name, max_detail_pages=max_detail_pages))

    if config.get("extract_drive_embeds"):
        for node in soup.select("iframe[src], iframe[data-src], embed[src], object[data]"):
            src = node.get("data-src") or node.get("src") or node.get("data") or ""
            parsed = urlparse(resolve_url(page_url, src) or "")
            match = re.search(r"/file/d/([\w-]+)", parsed.path)
            if parsed.hostname not in {"drive.google.com", "docs.google.com"} or not match:
                continue
            href = f"https://drive.google.com/file/d/{match.group(1)}/view"
            if href in seen_assets:
                continue
            # Google Sites renders the file name adjacent to its iframe. Use
            # an explicit title or a nearby heading, never the whole page title.
            title = node.get("title") or node.get("aria-label") or ""
            if not title or title.lower() in {"embedded files", "drive", "google drive"}:
                title = ""
                previous = node
                generic = {"訓練及活動通告", "訓練及活動取錄名單", "訓練及活動相片", "Embedded Files"}
                for _ in range(60):
                    previous = previous.find_previous(["p", "span", "h2", "h3", "h4"])
                    if previous is None:
                        break
                    candidate = previous.get_text(" ", strip=True)
                    if 5 <= len(candidate) <= 140 and candidate not in generic:
                        title = candidate
                        break
                if not title:
                    following = node.find_next(["h1", "h2", "h3", "h4", "p", "iframe"])
                    if following is not None and following.name != "iframe":
                        candidate = following.get_text(" ", strip=True)
                        if 5 <= len(candidate) <= 140 and candidate not in generic:
                            title = candidate
            record = make_asset_record(href, title, config)
            if record:
                seen_assets.add(href)
                assets.append(record)

    if not should_follow_detail_pages(config):
        return assets

    detail_limit = int(config.get("detail_max_pages") or max_detail_pages)
    for detail_url in detail_candidates[:detail_limit]:
        result = fetch_detail_page(name, detail_url, config)
        if not result:
            continue
        detail_soup = BeautifulSoup(result.html, "html.parser")
        for record in extract_detail_assets(detail_soup, result.url, config):
            if record["pdf_url"] in seen_assets:
                continue
            seen_assets.add(record["pdf_url"])
            assets.append(record)

    if not assets and (config.get('text_notice_selector') or config.get('notice_card_selector')):
        assets.extend(parse_text_notice_blocks(soup, page_url, config, name=name, max_detail_pages=max_detail_pages))

    return assets


# ─── Cache / Meta 工具 ───────────────────────────────────


def discover_listing_pages(soup: BeautifulSoup, page_url: str, config: Dict[str, Any]) -> List[str]:
    urls: List[str] = []
    seen: Set[str] = set()

    for u in config.get('listing_page_urls') or []:
        full = sanitize_url(resolve_url(page_url, u) or u, config.get('url_sanitize', []))
        if full and full not in seen:
            seen.add(full)
            urls.append(full)

    selectors = config.get('listing_link_selector') or []
    if isinstance(selectors, str):
        selectors = [selectors]
    for sel in selectors:
        for a in collect_anchor_nodes_by_selectors(soup, [sel], config):
            href = sanitize_url(resolve_url(page_url, a.get('href')) or '', config.get('url_sanitize', []))
            if not href or href in seen:
                continue
            if is_download_url(href):
                continue
            seen.add(href)
            urls.append(href)

    return urls

def build_regions(sources: Dict[str, Dict[str, Any]]) -> Dict[str, List[str]]:
    regions: Dict[str, List[str]] = {}
    for source_name, conf in sources.items():
        region = conf.get("region") or "未分類"
        regions.setdefault(region, []).append(source_name)
    return regions


def iter_records_from_cache(cache: Dict[str, Any]) -> List[Dict[str, Any]]:
    if isinstance(cache.get("notices"), list) and cache["notices"]:
        return [dict(x) for x in cache["notices"] if isinstance(x, dict)]

    grouped = cache.get("data") or {}
    records: List[Dict[str, Any]] = []
    if isinstance(grouped, dict):
        for source_name, arr in grouped.items():
            if not isinstance(arr, list):
                continue
            for item in arr:
                if not isinstance(item, dict):
                    continue
                record = dict(item)
                record.setdefault("source_site", source_name)
                records.append(record)
    return records


def merge_reviewed_backfills(remote_records, local_records):
    """Keep explicitly dated offline backfills through a remote cache refresh.

    No schema change or database write required. Remote inventory remains
    authoritative for ordinary records; only reviewed archive rows are overlaid.
    """
    merged = {(r.get("source_site"), r.get("pdf_url")): dict(r) for r in remote_records}
    for row in local_records:
        if row.get("source_site") == "Scout System":
            key = (row.get("source_site"), row.get("pdf_url") or row.get("url"))
            if all(key) and key not in merged:
                merged[key] = dict(row)
            continue
        if not row.get("backfilled_at") or not row.get("suppress_notifications"):
            continue
        key = (row.get("source_site"), row.get("pdf_url"))
        if key not in merged:
            merged[key] = dict(row)
        else:
            for field in ("captured_date", "published_date", "backfilled_at", "suppress_notifications"):
                if field in row:
                    merged[key][field] = row[field]
    return list(merged.values())


def build_grouped_cache(
    all_records: List[Dict[str, Any]],
    all_sources: Dict[str, Dict[str, Any]],
    last_updated: str,
) -> Dict[str, Any]:
    data = {source_name: [] for source_name in all_sources.keys()}
    normalized_records: List[Dict[str, Any]] = []

    for record in all_records:
        source_name = record.get("source_site") or "未知"
        source_conf = all_sources.get(source_name, {})
        normalized_title = clean_title(record.get("title", ""), source_conf) or fallback_title_from_url(record.get("pdf_url", ""), source_conf) or record.get("title", "") or record.get("pdf_url", "")
        normalized = {
            "source_site": source_name,
            "region": record.get("region", source_conf.get("region", "")),
            "pdf_url": record.get("pdf_url", ""),
            "title": normalized_title,
            "captured_date": record.get("captured_date", ""),
        }
        for key in ("published_date", "backfilled_at", "suppress_notifications"):
            if key in record:
                normalized[key] = record[key]
        if record.get("tags"):
            normalized["tags"] = list(record["tags"])
        normalized_records.append(normalized)
        entry = {
            "title": normalized_title,
            "url": normalized["pdf_url"],
            "pdf_url": normalized["pdf_url"],
            "date": normalized["captured_date"],
            "captured_date": normalized["captured_date"],
            "source_site": source_name,
            "region": normalized["region"],
        }
        for key in ("published_date", "backfilled_at", "suppress_notifications"):
            if key in normalized:
                entry[key] = normalized[key]
        if normalized.get("tags"):
            entry["tags"] = normalized["tags"]
        data.setdefault(source_name, []).append(entry)

    for source_name, arr in data.items():
        arr.sort(key=lambda x: ((x.get("date") or x.get("captured_date") or ""), x.get("title") or ""), reverse=True)

    def _notice_entry(r: Dict[str, Any]) -> Dict[str, Any]:
        entry = {
            "source_site": r.get("source_site", ""),
            "region": r.get("region", ""),
            "pdf_url": r.get("pdf_url", ""),
            "title": r.get("title", ""),
            "captured_date": r.get("captured_date", ""),
        }
        for key in ("published_date", "backfilled_at", "suppress_notifications"):
            if key in r:
                entry[key] = r[key]
        if r.get("tags"):
            entry["tags"] = list(r["tags"])
        return entry

    notices = sorted(
        [_notice_entry(r) for r in normalized_records],
        key=lambda x: ((x.get("captured_date") or ""), x.get("source_site") or "", x.get("title") or ""),
        reverse=True,
    )

    return {
        "last_updated": last_updated,
        "meta": {
            "version": "5.3.0",
            "total_sources": len(all_sources),
            "total_notices": len(notices),
            "design": "可下載資產抓取+列表頁內頁雙階段+來源隔離+盲信日期+30天沉底",
        },
        "data": data,
        "notices": notices,
        "_meta": {
            "version": "5.3.0",
            "regions": build_regions(all_sources),
            "source_order": list(all_sources.keys()),
            "total_sources": len(all_sources),
        }
    }


# ─── Supabase 操作 ────────────────────────────────────────
def supabase_fetch_all() -> List[Dict[str, Any]]:
    headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
    url = f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}?select=*&order=captured_date.desc&limit=10000"
    try:
        resp = SESSION.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            resp.encoding = 'utf-8'  # Supabase REST JSON 一定係 UTF-8
        return resp.json() if resp.status_code == 200 else []
    except Exception:
        return []


def supabase_upsert(records: List[Dict[str, Any]]):
    if not records:
        return
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",
    }
    url = f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}"
    for i in range(0, len(records), 100):
        batch = records[i:i+100]
        try:
            SESSION.post(url, headers=headers, json=batch, timeout=20)
        except Exception:
            pass


def supabase_update_records(records: List[Dict[str, Any]]):
    if not records:
        return
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json"
    }
    for rec in records:
        source_site = rec.get("source_site", "")
        asset_url = rec.get("pdf_url", "")
        if not source_site or not asset_url:
            continue
        payload = {
            "title": rec.get("title", ""),
            "region": rec.get("region", ""),
        }
        try:
            patch_url = (
                f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}"
                f"?source_site=eq.{quote(source_site, safe='')}"
                f"&pdf_url=eq.{quote(asset_url, safe='')}"
            )
            SESSION.patch(patch_url, headers=headers, json=payload, timeout=10)
        except Exception:
            pass


# ─── 本地 JSON 儲存 ────────────────────────────────────────
def load_local_cache() -> Dict[str, Any]:
    if CACHE_PATH.exists():
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"last_updated": "", "notices": [], "data": {}, "_meta": {}}


def save_local_cache(data: Dict[str, Any]):
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def load_fingerprints() -> Dict[str, Any]:
    if FINGERPRINTS_PATH.exists():
        try:
            with open(FINGERPRINTS_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_fingerprints(fp: Dict[str, Any]):
    with open(FINGERPRINTS_PATH, "w", encoding="utf-8") as f:
        json.dump(fp, f, ensure_ascii=False, indent=2)
        f.write("\n")


# ─── 單一來源處理 ──────────────────────────────────────────
def process_source(
    name: str,
    config: Dict[str, Any],
    fingerprints: Dict[str, Any],
    existing_keys: Set[Tuple[str, str]],
    today_str: str,
    force: bool = False,
    max_detail_pages: int = 12,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str, bool, Optional[str], bool]:
    print(f"  [{name}] {config.get('url', '')[:80]}...")

    result = fetch_main_page(name, config)
    if not result:
        # If fetch_main_page returns None, it usually means network error or API error
        return [], [], fingerprints.get(name, ""), True, None, True

    soup = BeautifulSoup(result.html, "html.parser")
    fp_selector = config.get("fingerprint_selector", "body")
    new_fp = compute_fingerprint(soup, fp_selector)
    old_fp = fingerprints.get(name, "")

    if not force and not config.get("always_check_listing_pages") and new_fp and old_fp and new_fp == old_fp:
        tag = "🎭 PW" if result.engine == "playwright" else "⏭️"
        print(f"  [{name}] {tag} 指紋相同，跳過 (0.1s)")
        return [], [], new_fp, True, result.engine, False

    assets = extract_assets_from_listing(
        name=name,
        soup=soup,
        page_url=result.url,
        config=config,
        max_detail_pages=max_detail_pages,
    )

    if config.get('follow_listing_pages'):
        listing_pages = discover_listing_pages(soup, result.url, config)
        listing_limit = int(config.get('listing_max_pages') or len(listing_pages) or 0)
        seen_asset_urls = {a['pdf_url'] for a in assets}
        for listing_url in listing_pages[:listing_limit]:
            try:
                sub = fetch_page(listing_url, config, force_playwright=bool(config.get('listing_use_playwright')))
                if sub.status_code >= 400:
                    raise RuntimeError(f"listing HTTP {sub.status_code}")
                sub_soup = BeautifulSoup(sub.html, 'html.parser')
                sub_assets = extract_assets_from_listing(
                    name=name,
                    soup=sub_soup,
                    page_url=sub.url,
                    config=config,
                    max_detail_pages=max_detail_pages,
                )
                for rec in sub_assets:
                    if rec['pdf_url'] in seen_asset_urls:
                        continue
                    seen_asset_urls.add(rec['pdf_url'])
                    assets.append(rec)
            except Exception as exc:
                print(f"  [{name}] ❌ 子列表抓取失敗: {listing_url}: {type(exc).__name__}")
                return [], [], old_fp, False, result.engine, True

    if not assets:
        # v5.6.25 (2026-10-30)：抽出 0 個資產 = 呢一頁實際冇內容（空殼／被擋／改版），
        # 唔係「無變動」。以前會把空殼嘅指紋寫入 fingerprints，下一次就靜靜咁
        # 「指紋相同 → 跳過」，來源永遠唔會再更新（九龍城區 2026-09-26 起就係咁）。
        # 現在：保留舊指紋（下輪一定重試）並記入 error_sources（dashboard 見到）。
        print(f"  [{name}] ⚠️ 指紋變動但無可下載資產（保留舊指紋，下輪重試）")
        return [], [], old_fp, False, result.engine, True

    region = config.get("region", "")
    new_records: List[Dict[str, Any]] = []
    updated_records: List[Dict[str, Any]] = []

    # 同一來源、兩個 PDF 卻同一標題 = 典型張冠李戴。唔阻擋寫入，但要喺 log 爆出嚟。
    title_owners: Dict[str, str] = {}
    for item in assets:
        title = item.get("title") or ""
        url = item.get("pdf_url") or ""
        if not title or not url:
            continue
        prev = title_owners.get(title)
        if prev and prev != url:
            print(f"  [{name}] ⚠️ 標題重複（可能張冠李戴）: {title[:50]} | {prev} vs {url}")
        else:
            title_owners[title] = url

    for item in assets:
        asset_url = item["pdf_url"]
        key = (name, asset_url)
        payload = {
            "source_site": name,
            "region": region,
            "pdf_url": asset_url,
            "title": item["title"],
            "captured_date": today_str,
        }
        # 選配 tag_selector 抓到嘅站方標籤（例如小工具嘅支部標籤）
        if item.get("tags"):
            payload["tags"] = list(item["tags"])
        if key in existing_keys:
            # ⚠️ 保留舊 captured_date：不要覆寫已存在項目的入庫日期
            payload.pop("captured_date", None)
            updated_records.append(payload)
        else:
            new_records.append(payload)
            existing_keys.add(key)

    tag = "🎭" if result.engine == "playwright" else ""
    print(f"  [{name}] {tag} 🆕{len(new_records)} 🔄{len(updated_records)} 📎{len(assets)}")
    return new_records, updated_records, new_fp, False, result.engine, False


# ─── CLI ──────────────────────────────────────────────────
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scout Notice Library v5.6.20 crawler")
    parser.add_argument("--dry-run", action="store_true", help="只預覽，不寫入 cache / fingerprints")
    parser.add_argument("--dry", action="store_true", help="同 --dry-run")
    parser.add_argument("--source", action="append", help="只跑指定來源，可重複使用")
    parser.add_argument("--force", action="store_true", help="忽略指紋快取，強制重跑")
    parser.add_argument("--max-detail-pages", type=int, default=12, help="每個來源最多深挖多少個內頁")
    return parser.parse_args()


# ─── 主程式 ───────────────────────────────────────────────
def main(
    dry_run: bool = False,
    only_sources: Optional[List[str]] = None,
    force: bool = False,
    max_detail_pages: int = 12,
):
    print("═" * 60)
    print("🦅 全港童軍通告自動化圖書館 v5.6.20")
    print("   可下載資產抓取 + 來源隔離 + 多來源分組 cache")
    pw_status = "✅ 已安裝" if _playwright_available else "⚠️ 未安裝 (動態網站將跳過)"
    print(f"   Playwright: {pw_status}")
    print(f"   啟動: {hkt_now_str()}")
    print("═" * 60)

    if not SOURCES_PATH.exists():
        print(f"❌ 找不到 {SOURCES_PATH}")
        sys.exit(1)

    with open(SOURCES_PATH, "r", encoding="utf-8") as f:
        root = json.load(f)
    all_sources = root.get("sources", {})
    sources = dict(all_sources)

    if only_sources:
        missing = [s for s in only_sources if s not in sources]
        if missing:
            print(f"❌ 找不到來源: {', '.join(missing)}")
            sys.exit(1)
        sources = {k: sources[k] for k in only_sources}

    pw_count = sum(1 for s in sources.values() if s.get("use_playwright"))
    print(f"📋 {len(sources)} 個來源 ({pw_count} 需 Playwright, {len(sources)-pw_count} 靜態)\n")

    today_str = hkt_today_str()
    now_str = hkt_now_str()

    fingerprints = load_fingerprints()
    local_cache = load_local_cache()
    local_records = iter_records_from_cache(local_cache)

    existing_keys: Set[Tuple[str, str]] = set()
    local_record_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for record in local_records:
        raw_url = record.get("pdf_url", "")
        fixed_url = normalize_known_double_pdf_url(raw_url)
        if fixed_url != raw_url:
            record = dict(record)
            record["pdf_url"] = fixed_url
            if "url" in record:
                record["url"] = fixed_url
        key = (record.get("source_site", ""), record.get("pdf_url", ""))
        if not all(key):
            continue
        existing_keys.add(key)
        if key in local_record_map:
            prev = local_record_map[key]
            prev_cap = str(prev.get("captured_date") or "")
            cur_cap = str(record.get("captured_date") or "")
            if cur_cap and (not prev_cap or cur_cap < prev_cap):
                prev["captured_date"] = cur_cap
        else:
            local_record_map[key] = record

    if USE_SUPABASE:
        for record in supabase_fetch_all():
            key = (record.get("source_site", ""), record.get("pdf_url", ""))
            if all(key):
                existing_keys.add(key)

    all_new: List[Dict[str, Any]] = []
    all_updated: List[Dict[str, Any]] = []
    skipped = 0
    processed = 0
    pw_used = 0
    errors = 0
    error_sources: List[str] = []
    skipped_sources: List[str] = []

    source_items = list(sources.items())
    for i, (name, source_config) in enumerate(source_items, 1):
        print(f"[{i}/{len(source_items)}] {name}")
        # enabled=false 的來源：未啟用（例如網址待定），直接跳過，不計錯誤
        if source_config.get("enabled") is False:
            print(f"  [{name}] ⏭️ 標記為 enabled=false（未啟用），直接跳過")
            skipped += 1
            skipped_sources.append(f"{name} (disabled)")
            fingerprints[name] = fingerprints.get(name, "")
            continue
        # 標記為 expected_empty 的來源：直接跳過，不計錯誤，節省每日手動跑時間
        if source_config.get("expected_empty"):
            print(f"  [{name}] ⏭️ 標記為 expected_empty，直接跳過")
            skipped += 1
            skipped_sources.append(f"{name} (expected_empty)")
            fingerprints[name] = fingerprints.get(name, "")  # v5.6.15: 空白 hash，不寫字串
            continue
        try:
            new_recs, updated, fp, skip, engine, has_err = process_source(
                name=name,
                config=source_config,
                fingerprints=fingerprints,
                existing_keys=existing_keys,
                today_str=today_str,
                force=force,
                max_detail_pages=max_detail_pages,
            )
            fingerprints[name] = fp
            if skip:
                skipped += 1
                skipped_sources.append(name)
                processed += 1  # v5.6.15: skip means fingerprint match but page was fetched
            elif engine == "playwright":
                pw_used += 1  # v5.6.15: skip 時不計入
                processed += 1
            else:
                processed += 1
            if has_err:
                errors += 1
                error_sources.append(name)
            all_new.extend(new_recs)
            all_updated.extend(updated)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"  [{name}] 🚨 處理過程中發生未預期錯誤跳過: {e}")
            skipped += 1
            skipped_sources.append(f"{name} (exception: {e})")
            error_sources.append(f"{name} (exception: {e})")

        if i < len(source_items):
            import random as _random
            time.sleep(_random.uniform(1.5, 4.0))  # v5.6.15: 拉長防封

    daily_new = 0  # v5.6.23 (P8): 見下面 merged_records 之後嘅說明
    if not dry_run:
        if USE_SUPABASE:
            supabase_upsert(all_new)
            supabase_update_records(all_updated)

        # cache.json is the public CDN contract and must be rebuilt in *both*
        # local and Supabase modes.  Previously Supabase mode wrote only the
        # database, which made a newly-added anonymous Push setup appear to
        # stop cache.json (and therefore notification candidate) updates.
        for record in all_new:
            key = (record["source_site"], record["pdf_url"])
            local_record_map[key] = record
        for rec in all_updated:
            key = (rec.get("source_site", ""), rec.get("pdf_url", ""))
            if key in local_record_map:
                # ⚠️ 保留舊 captured_date：只更新標題/分區，不覆寫入庫日期
                local_record_map[key]["title"] = rec.get("title", local_record_map[key].get("title", ""))
                local_record_map[key]["region"] = rec.get("region", local_record_map[key].get("region", ""))

        # When Supabase is healthy, it is the complete persistent source of
        # truth.  If its read path is briefly unavailable, preserve the local
        # cache plus this run's changes rather than replacing the public feed
        # with an empty file.
        merged_records = list(local_record_map.values())
        if USE_SUPABASE:
            remote_records = supabase_fetch_all()
            if remote_records:
                merged_records = merge_reviewed_backfills(remote_records, list(local_record_map.values()))

        # v5.6.23 (P8): 一日有兩個 writer —— GitHub Actions 00:15 HKT (`python core.py`)
        # 同本機 run-local-scrape.bat 05:00 HKT (`python core.py --force`)。
        # `last_run.new` 只反映「最後一次 run 自己新增咗幾多」，所以第二次 run 會蓋走
        # 第一次嘅成果：2026-09-19 dashboard 顯示 new=8，但 cache 入面其實有 14 筆今日入庫。
        # `daily_new` 由 merged cache 反數 captured_date == 今日，兩個 writer 都會寫出同一個
        # 正確總數，唔會互相蓋走。`last_run.new` 保留原義（本輪增量），唔影響舊 consumer。
        _today = hkt_today_str()
        daily_new = sum(1 for r in merged_records if (r.get("captured_date") or "") == _today)

        grouped_cache = build_grouped_cache(merged_records, all_sources, now_str)
        # Scout System 由 tools/scrape_appstore.py 獨立維護（sources.json 設為 enabled=false）。
        # core.py 重建 grouped_cache 時必須保留既有 data["Scout System"] 同 _meta["appstore"]，
        # 否則每日先跑 core.py 會洗走 App Store catalog 同 known_dates baseline，
        # 導致緊接嘅 scrape_appstore.py 誤將舊 APP 當成「今日新上架」。
        prev_ss = (local_cache.get("data") or {}).get("Scout System")
        if isinstance(prev_ss, list) and prev_ss and not any(r.get("source_site") == "Scout System" for r in all_new):
            grouped_cache.setdefault("data", {})["Scout System"] = prev_ss
        prev_appstore = (local_cache.get("_meta") or {}).get("appstore")
        if isinstance(prev_appstore, dict) and prev_appstore:
            grouped_cache.setdefault("_meta", {})["appstore"] = prev_appstore
        grouped_cache.setdefault("_meta", {})["has_errors"] = (errors > 0)
        grouped_cache.setdefault("_meta", {})["expected_empty_sources"] = [
            name for name, cfg in sources.items() if cfg.get("expected_empty")
        ]
        grouped_cache.setdefault("_meta", {})["last_run"] = {
            "updated_at": now_str,
            "new": len(all_new),
            "updated": len(all_updated),
            "daily_new": daily_new,
            "skipped": skipped,
            "processed": processed,
            "playwright_used": pw_used,
            "error_sources": error_sources,
            "skipped_sources": skipped_sources,
        }
        save_local_cache(grouped_cache)
        save_fingerprints(fingerprints)

    close_browser()

    print(f"\n{'═'*60}")
    print("📊 執行報告 v5.6.20")
    print(f"   🆕 新通告:     {len(all_new)}")
    print(f"   📅 今日入庫:   {daily_new}   ← cache 內 captured_date == 今日，跨 writer 累計")
    print(f"   🔄 更新時間戳: {len(all_updated)}")
    print(f"   ⏭️  指紋相同:   {skipped}")
    print(f"   🔍 指紋變動:   {processed}")
    unresolved_details = 0
    if not dry_run:
        for source, arr in (grouped_cache.get("data") or {}).items():
            if not isinstance(arr, list):
                continue
            cfg = all_sources.get(source) or {}
            unresolved_details += sum(
                1 for it in arr
                if is_notice_placeholder_url(str(it.get("pdf_url") or ""), cfg)
            )
    if unresolved_details:
        print(f"   🔗 今日未跟到真檔案: {unresolved_details}   ← 卡係真嘅，連結暫時係內頁 URL（等下次再試）")
    print(f"   🎭 Playwright: {pw_used} 次")
    print(f"   💾 模式:       {'Supabase' if USE_SUPABASE else '本地 JSON'}")
    print(f"   🧪 Dry run:    {'是' if dry_run else '否'}")
    print(f"   🕐 {now_str}")
    print("═" * 60)

    if all_new:
        print("\n🔍 新資產抽樣:")
        for rec in all_new[:5]:
            print(f"   [{rec['source_site']}] {rec['title'][:70]}")

    return {
        "new": len(all_new),
        "updated": len(all_updated),
        "skipped": skipped,
        "processed": processed,
        "pw_used": pw_used,
    }


if __name__ == "__main__":
    args = parse_args()
    main(
        dry_run=args.dry_run or args.dry,
        only_sources=args.source,
        force=args.force,
        max_detail_pages=args.max_detail_pages,
    )
