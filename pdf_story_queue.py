#!/usr/bin/env python3
"""PDF Story queue: today's PDF notices + Supabase pending carryover.

User 2026-11-29: PDF full image as STORY (not POST). No data extraction —
any notice with pdf_url qualifies. Daily cap 20 (IG safety headroom);
if today's notices exceed the cap, the remainder stays pending in
Supabase state and is posted tomorrow (user: 怕觸 IG 上限就暫存明天先上).

Start point: scan forward from the persisted last_scanned_date **inclusive**
through today, so (a) runs delayed across midnight catch notices from skipped
days, and (b) notices the daily scrape adds with captured_date = the checkpoint
day AFTER that day's story run are not permanently skipped (2026-12-15 fix:
7 notices captured 2026-12-12 were never queued under the old exclusive +1
start because the scrape runs ~14:00-21:00 HKT, after the ~00:00-04:00 HKT
story run). Re-scanning the checkpoint day is idempotent: published and
pending keys dedup, and state["failed"] keys (parked permanently-unfetchable
PDFs, e.g. hkscout-ekr.org wpdmdl HTML interstitials) are never requeued.
On migration from the older state format, start at today and persist the
checkpoint; do not replay any pre-upgrade dates. Pending from earlier runs
still carries over. State shape (Supabase):
  {"pending": [{"key","title","pdf_url","source_site","region","date","captured_date","url"}, ...],
   "published": ["source\\x1furl", ...],
   "failed": ["source\\x1furl", ...],
   "daily_counts": {"YYYY-MM-DD": n}, "last_scanned_date": "YYYY-MM-DD"}

stdlib only, no network.
"""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

HKT = timezone(timedelta(hours=8))
MAX_DAILY_STORIES = 20
TOOLS_SOURCES = {"Scout System"}


def today_hkt(now: datetime | None = None) -> str:
    now = now or datetime.now(HKT)
    return now.astimezone(HKT).strftime("%Y-%m-%d")


def notice_identity(item: dict) -> tuple[str, str]:
    url = str(item.get("pdf_url") or item.get("url") or "").strip()
    parsed = urlsplit(url)
    drive = re.search(r"/file/d/([\w-]+)", parsed.path)
    query_id = parse_qs(parsed.query).get("id", [""])[0]
    if parsed.hostname in {"drive.google.com", "docs.google.com"} and (drive or query_id):
        url_key = "drive:" + (drive.group(1) if drive else query_id)
    else:
        host = (parsed.hostname or "").removeprefix("www.")
        url_key = host + parsed.path.lower() + ("?" + parsed.query if parsed.query else "")
    title = unicodedata.normalize("NFKC", str(item.get("title") or "")).casefold()
    title_key = re.sub(r"[\W_]+", "", title)
    return url_key, title_key


def notice_key(source_site: str, pdf_url: str) -> str:
    return f"{source_site}\x1f{pdf_url}"


def _notices_in_range(cache: dict, start_date: str, today: str) -> list[dict]:
    """Return eligible PDF notices captured from start_date through today."""
    items: list[dict] = []
    for section, arr in (cache.get("data") or {}).items():
        if not isinstance(arr, list):
            continue
        for it in arr:
            if not isinstance(it, dict) or it.get("suppress_notifications"):
                continue
            captured_date = str(it.get("captured_date") or "")[:10]
            if not (start_date <= captured_date <= today):
                continue
            source_site = str(it.get("source_site") or section).strip()
            if source_site in TOOLS_SOURCES:
                continue
            pdf_url = str(it.get("pdf_url") or "").strip()
            if not pdf_url:
                continue
            title = str(it.get("title") or "").strip()
            if not title:
                continue
            items.append({
                "title": title,
                "url": str(it.get("url") or pdf_url).strip(),
                "pdf_url": pdf_url,
                "region": str(it.get("region") or section or source_site).strip(),
                "source_site": source_site,
                "date": str(it.get("date") or "")[:10].strip(),
                "captured_date": str(it.get("captured_date") or "")[:10],
                "key": notice_key(source_site, pdf_url),
            })
    items.sort(key=lambda x: (x["captured_date"] or "9999-99-99", x["date"] or "9999-99-99", x["source_site"], x["title"]))
    return items


def build_queue(cache: dict, state: dict | None, today: str, limit: int | None = None) -> dict:
    state = state or {}
    published: set[str] = set(state.get("published") or [])
    # 2026-12-15：park 咗嘅永久壞連結（state.failed）唔可以再入 queue——
    # 否則一條壞 item 霸住個 queue 就會重演 12-12 起嘅全面停擺。
    failed_keys: set[str] = {str(k) for k in (state.get("failed") or []) if str(k).strip()}
    pending: list[dict] = [
        p for p in (state.get("pending") or [])
        if str(p.get("key") or "") not in failed_keys
    ]
    daily_counts: dict = state.get("daily_counts") or {}
    already_today = int(daily_counts.get(today, 0) or 0)
    remaining = max(0, MAX_DAILY_STORIES - already_today)
    cap = min(limit, remaining) if limit and limit > 0 else remaining
    cap = min(cap, MAX_DAILY_STORIES)

    # A new-format state records the last fully scanned date. On first run
    # after upgrade, start at today (no historical backfill); after that,
    # scan every captured date since the prior checkpoint, inclusive.
    # 2026-12-15：inclusive（唔再 +1 日）——scrape 每日喺 story run 之後先
    # 寫入當日 captured_date，exclusive start 會令嗰日嘅通告永久消失；
    # 重掃 checkpoint 日靠 published／pending key 去重，唔會重複出帖。
    last_scanned = str(state.get("last_scanned_date") or "")[:10]
    if last_scanned:
        start_date = min(last_scanned, today)
    else:
        start_date = today

    # Merge missed-date + today's notices into pending (deduplicate by key + identity).
    known_keys = {str(p.get("key") or "") for p in pending} | published | failed_keys
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for p in pending:
        u, t = notice_identity(p)
        if u:
            seen_urls.add(u)
        if t:
            seen_titles.add(t)
    for item in _notices_in_range(cache, start_date, today):
        if item["key"] in known_keys:
            continue
        u, t = notice_identity(item)
        if (u and u in seen_urls) or (t and t in seen_titles):
            continue
        pending.append(item)
        known_keys.add(item["key"])
        if u:
            seen_urls.add(u)
        if t:
            seen_titles.add(t)

    picked = pending[:cap]
    generated = datetime.now(HKT).astimezone(HKT)
    return {
        "version": 1,
        "today": today,
        "scan_start_date": start_date,
        "scanned_through": today,
        "generated_at": generated.strftime("%Y-%m-%d %H:%M:%S %z"),
        "cache_last_updated": cache.get("last_updated") or "",
        "candidate_count": len(pending),
        "pending_count": len(pending),
        "already_published_today": already_today,
        "remaining_today": remaining,
        "count": len(picked),
        "items": picked,
        # Full pending (including picked) for state write-back after publish.
        "pending_all": pending,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 PDF Story 清單 pdf-story-queue.json")
    ap.add_argument("--cache", default="cache.json")
    ap.add_argument("--state", default=None)
    ap.add_argument("--out", default="pdf-story-queue.json")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--today", default=None)
    args = ap.parse_args(argv)

    cache = json.loads(Path(args.cache).read_text(encoding="utf-8"))
    state = None
    if args.state:
        try:
            state = json.loads(Path(args.state).read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {"pending": [], "published": [], "daily_counts": {}}
    today = args.today or today_hkt()
    queue = build_queue(cache, state, today, args.limit or None)
    Path(args.out).write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PDF Story queue: {queue['count']} picked, pending {queue['pending_count']}, "
          f"already today {queue['already_published_today']}, remaining {queue['remaining_today']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
