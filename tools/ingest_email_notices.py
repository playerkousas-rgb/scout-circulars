#!/usr/bin/env python3
"""總會「通告提示服務」電郵 → cache.json / enrich.json（2026-12-30）。

背景：2026-12-30 起 scout.org.hk 全站開到 Cloudflare 最強，GitHub Actions、
Vercel、Supabase 嘅出口 IP 全部食「Just a moment...」，總會列表同 PDF 都
抽唔到。但總會本身會寄「通告提示服務」電郵俾會員，電郵入面直接列出：

    <分類標題，例如「傳訊及公共事務署通告」>
    <通告名>（連結文字）  <直連 PDF 網址>

`tools/hq_email_alert.gs` 喺用戶自己嘅 Google 帳戶每 5 分鐘抄一次 Gmail，
寫落 Google Sheet；呢個 script 讀 Sheet 嘅 CSV 匯出，照抄入 JSON：

  * `cache.json`：`data["總會"]` ＋ `notices` 兩份副本，一律帶
    `backfilled_at` ＋ `suppress_notifications=True`（唔發通知、唔上 Story；
    `core.merge_reviewed_backfills` 重建 cache 時會保留返）。
  * `enrich.json`：`method="hq-email-alert"`、`title_check="verified"`；
    `title` 來自電郵連結文字（NFKC 正規化，同 `core.clean_title` 一致）、
    日期＝電郵收到日（HKT）——電郵有延遲，所以只供前端時間窗遞減，
    唔係官網發出日；`deadline`／`audience`／`fee` 留空（PDF 仲未抽到內容）。

冪等：`cache` 已有同一個通告（`www` 有無都當同一份）就略過。
未設定 `HQ_EMAIL_SHEET_CSV` 就靜靜略過（exit 0），唔會阻住每日抓取。

用法：
    python tools/ingest_email_notices.py [--csv URL_OR_PATH] [--dry-run]
                                         [--strict] [--publish]
"""

from __future__ import annotations

import argparse
import csv
import datetime
import html
import io
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
import urllib.request
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from enrich import ENRICH_VERSION  # noqa: E402
from subscription_tagging import extract_subscription_metadata  # noqa: E402

CACHE_PATH = ROOT / "cache.json"
ENRICH_PATH = ROOT / "enrich.json"

SOURCE = "總會"
METHOD = "hq-email-alert"
REVIEW_LABEL = "hq-email-alert 2026-12-30"

HKT = datetime.timezone(datetime.timedelta(hours=8))
CIRCULAR_RE = re.compile(r"/uploads/tc/circulars/\d+/", re.IGNORECASE)
DATE_RE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
SUFFIX_RE = re.compile(r"\.(pdf|docx?|xlsx?|xls|pptx?|zip|rtf|csv)$", re.IGNORECASE)

# Google Sheet CSV 表頭 → 內部欄位名（ Apps Script 寫嘅表頭喺 tools/hq_email_alert.gs ）
COLUMN_ALIASES: Dict[str, tuple] = {
    "pdf_url": ("pdf_url", "url", "link", "連結", "網址"),
    "title": ("title", "通告名", "標題", "name"),
    "date": ("received_at", "emailed_at", "date", "received", "日期"),
    "section": ("section", "分類", "部門"),
    "subject": ("subject", "主旨"),
    "message_id": ("message_id", "msgid", "id"),
}


def hkt_today() -> str:
    return datetime.datetime.now(HKT).strftime("%Y-%m-%d")


def hkt_now() -> str:
    return datetime.datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S")


def normalize_url(raw: Any) -> str:
    """正規化通告網址：https、去 `www.`（對齊 cache 多數寫法）、去 fragment。

    `cache.json` 入面同一份通告有時寫 `https://scout.org.hk/...`、有時寫
    `https://www.scout.org.hk/...`（188 條兩種都出現過），電郵俾嘅係 `www.`
    版本——統一轉做無 `www` 先去重，唔係會重複入庫。
    """
    url = html.unescape(str(raw or "")).strip().strip("<>\"'")
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    url = url.replace("&amp;", "&")
    url = re.sub(r"^http://", "https://", url, flags=re.IGNORECASE)
    url = url.split("#", 1)[0]
    if not url.lower().startswith(("http://", "https://")):
        return ""
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if host in ("www.scout.org.hk", "scout.org.hk"):
        host = "scout.org.hk"
    return urlunsplit((parts.scheme.lower(), host, parts.path, parts.query, ""))


def normalize_title(raw: Any) -> str:
    """通告名正規化：HTML entity、NFKC（全形冒號→半形）、去檔案副檔名。"""
    title = html.unescape(str(raw or ""))
    title = unicodedata.normalize("NFKC", title)
    title = re.sub(r"[\u200b-\u200f\ufeff]", "", title)
    title = re.sub(r"\s+", " ", title).strip()
    title = SUFFIX_RE.sub("", title).strip()
    return title


def parse_date(raw: Any, default: str) -> str:
    """電郵日期 → `YYYY-MM-DD`（HKT）。接受 `2026-12-30 08:12`、ISO、epoch ms。"""
    text = str(raw or "").strip()
    if not text:
        return default
    match = DATE_RE.search(text)
    if match:
        try:
            return datetime.date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
        except ValueError:
            return default
    if text.isdigit() and len(text) >= 12:
        try:
            moment = datetime.datetime.fromtimestamp(int(text) / 1000, HKT)
            return moment.date().isoformat()
        except (OverflowError, OSError, ValueError):
            return default
    return default


def csv_url(raw: str) -> str:
    """把 Google Sheet 編輯連結轉做 CSV 匯出連結（已經係 CSV 就原樣返回）。"""
    match = re.match(r"https?://docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]+)", raw or "")
    if not match:
        return raw
    gid_match = re.search(r"gid=(\d+)", raw)
    url = f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?format=csv"
    if gid_match:
        url += f"&gid={gid_match.group(1)}"
    return url


def fetch_csv(source: str) -> str:
    """由 URL 或本機檔案讀 CSV 內容。"""
    if source.lower().startswith(("http://", "https://")):
        request = urllib.request.Request(
            csv_url(source),
            headers={"User-Agent": "scout-circulars-ingest/1.0 (+daily-notice-backfill)"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
        return payload.decode("utf-8-sig", errors="replace")
    return Path(source).read_text(encoding="utf-8-sig")


def _pick(row: Dict[str, str], field: str) -> str:
    for alias in COLUMN_ALIASES[field]:
        value = row.get(alias)
        if value:
            return str(value).strip()
    return ""


def parse_rows(text: str) -> List[Dict[str, str]]:
    """CSV → 內部 dict（pdf_url／title／date／section／subject／message_id）。"""
    reader = csv.DictReader(io.StringIO(text))
    rows: List[Dict[str, str]] = []
    for raw in reader:
        row = {(key or "").strip().lower(): (value or "").strip() for key, value in raw.items()}
        if not any(row.values()):
            continue
        rows.append({
            "pdf_url": _pick(row, "pdf_url"),
            "title": _pick(row, "title"),
            "date": _pick(row, "date"),
            "section": _pick(row, "section"),
            "subject": _pick(row, "subject"),
            "message_id": _pick(row, "message_id"),
        })
    return rows


def _existing_urls(cache: Dict[str, Any]) -> set:
    urls = set()
    data = cache.get("data")
    if isinstance(data, dict):
        grouped = data.get(SOURCE)
        if isinstance(grouped, list):
            for item in grouped:
                if isinstance(item, dict):
                    urls.add(normalize_url(item.get("pdf_url") or item.get("url")))
    notices = cache.get("notices")
    if isinstance(notices, list):
        for item in notices:
            if isinstance(item, dict):
                urls.add(normalize_url(item.get("pdf_url") or item.get("url")))
    urls.discard("")
    return urls


def ingest(
    cache: Dict[str, Any],
    enrich: Dict[str, Any],
    rows: Iterable[Dict[str, str]],
    today: Optional[str] = None,
    now: Optional[str] = None,
) -> Dict[str, int]:
    """把電郵通告抄入 `cache` 同 `enrich`（冪等，直接改傳入嘅 dict）。"""
    today = today or hkt_today()
    now = now or hkt_now()
    data = cache.get("data")
    if not isinstance(data, dict):
        data = cache["data"] = {}
    grouped = data.get(SOURCE)
    if not isinstance(grouped, list):
        grouped = data[SOURCE] = []
    notices = cache.get("notices")
    if not isinstance(notices, list):
        notices = cache["notices"] = []

    known = _existing_urls(cache)
    injected = 0
    skipped_existing = 0
    skipped_invalid = 0

    for row in rows:
        url = normalize_url(row.get("pdf_url"))
        if not url or not CIRCULAR_RE.search(url):
            skipped_invalid += 1
            continue
        if url in known:
            skipped_existing += 1
            continue

        title = normalize_title(row.get("title"))
        if not title:
            skipped_invalid += 1
            continue

        date = parse_date(row.get("date"), today)
        section = str(row.get("section") or "").strip()
        metadata = extract_subscription_metadata(title, "", "", source=SOURCE)
        evidence = (
            f"總會「通告提示服務」電郵（{section or '電郵'}）{date} 收到；"
            f"通告名同網址照電郵原文，發出日期以電郵收到日為準（電郵有延遲），"
            f"deadline／audience 待 PDF 補抽"
        )

        grouped.append({
            "title": title,
            "url": url,
            "pdf_url": url,
            "date": date,
            "captured_date": date,
            "source_site": SOURCE,
            "region": SOURCE,
            "published_date": date,
            "backfilled_at": today,
            "suppress_notifications": True,
        })
        notices.append({
            "source_site": SOURCE,
            "region": SOURCE,
            "pdf_url": url,
            "title": title,
            "captured_date": date,
            "published_date": date,
            "backfilled_at": today,
            "suppress_notifications": True,
        })
        enrich[url] = {
            "source": SOURCE,
            "title": title,
            "deadline": "",
            "audience": "",
            "audience_evidence": "",
            "fee": "",
            "categories": metadata["categories"],
            "branch_tags": metadata["branch_tags"],
            "subscription_tags": metadata["subscription_tags"],
            "subscription_tag_details": metadata["subscription_tag_details"],
            "subscription_catalog_version": metadata["catalog_version"],
            "method": METHOD,
            "error": "",
            "title_check": "verified",
            "published_date": date,
            "reviewed_at": today,
            "date_evidence": evidence,
            "evidence_url": url,
            "email_section": section,
            "email_subject": str(row.get("subject") or ""),
            "enriched_at": now,
            "enrich_version": ENRICH_VERSION,
            "notice_correction": REVIEW_LABEL,
        }
        known.add(url)
        injected += 1

    if injected:
        grouped.sort(
            key=lambda x: ((x.get("date") or x.get("captured_date") or ""), x.get("title") or ""),
            reverse=True,
        )
        notices.sort(
            key=lambda x: ((x.get("captured_date") or ""), x.get("source_site") or "", x.get("title") or ""),
            reverse=True,
        )
        meta = cache.get("meta")
        if isinstance(meta, dict) and "total_notices" in meta:
            meta["total_notices"] = len(notices)
        # 前端顯示「cache 最後更新」；呢個 script 冇行 core.py，要自己推一下。
        cache["last_updated"] = now

    return {
        "ingested": injected,
        "skipped_existing": skipped_existing,
        "skipped_invalid": skipped_invalid,
    }


def _publish() -> None:
    """有新通告時即刻發佈 data snapshot（獨立 hourly workflow 用）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import data_snapshot  # noqa: E402

    data_snapshot.publish()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="總會電郵提示（Gmail → Google Sheet CSV）→ cache.json / enrich.json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--csv",
        default=os.environ.get("HQ_EMAIL_SHEET_CSV", ""),
        help="Google Sheet CSV 匯出連結或本機 CSV 路徑（預設取環境變數 HQ_EMAIL_SHEET_CSV）",
    )
    parser.add_argument("--today", default="", help="覆寫今日日期（YYYY-MM-DD，測試用）")
    parser.add_argument("--dry-run", action="store_true", help="只報告，唔寫檔")
    parser.add_argument("--strict", action="store_true", help="CSV 攞唔到時 exit 1（預設只警告）")
    parser.add_argument("--publish", action="store_true", help="有新通告就即刻 data_snapshot.publish()")
    args = parser.parse_args(argv)

    if not args.csv:
        print("HQ email ingest: 未設定 HQ_EMAIL_SHEET_CSV，略過（唔影響每日抓取）")
        return 0

    try:
        text = fetch_csv(args.csv)
    except Exception as exc:  # noqa: BLE001 — 要講明咩原因，唔可以靜靜失敗
        print(f"::warning::HQ email ingest: 攞唔到 CSV（{args.csv}）：{exc}")
        print(f"HQ email ingest: 攞唔到 CSV：{exc}", file=sys.stderr)
        return 1 if args.strict else 0

    rows = parse_rows(text)
    cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    enrich = json.loads(ENRICH_PATH.read_text(encoding="utf-8"))
    summary = ingest(cache, enrich, rows, today=args.today or None)

    if args.dry_run:
        print(
            "HQ email ingest [dry-run]: "
            + ", ".join(f"{key}={value}" for key, value in summary.items())
        )
        return 0

    if summary["ingested"]:
        ENRICH_PATH.write_text(json.dumps(enrich, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.publish:
            _publish()

    print(
        "HQ email ingest: "
        + ", ".join(f"{key}={value}" for key, value in summary.items())
    )
    print(f"INGESTED={summary['ingested']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())