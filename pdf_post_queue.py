#!/usr/bin/env python3
"""PDF POST queue: pick today's unpublished PDF notices for IG feed trial.

No data extraction needed (unlike Story which requires title/date/source/
category/region/attachment/deadline/audience/fee). Any notice with a
pdf_url qualifies. Only captured_date == today (HKT) is eligible — old
backlog is NOT backfilled (user 2026-11-28: start from today's notices,
do not post old ones). Daily cap 20 (user trial rule); today's remaining
= 20 - already published today (from Supabase state). State only prevents
same-day duplicates if the workflow runs twice; it does not carry old
notices to another day.

stdlib only, no network. State file is Supabase-managed (see
.github/scripts/pdf_post_storage.py); this script only reads cache.json
and an optional --state file to exclude published IDs.

Identity: (source_site, pdf_url) — same as core.py / notify.py.
Sorting: date, source, title (today's notices only).
"""
from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import re

HKT = timezone(timedelta(hours=8))
MAX_DAILY_POSTS = 20
TOOLS_SOURCES = {"Scout System"}  # same as story_queue.py / index.html


def today_hkt(now: datetime | None = None) -> str:
    now = now or datetime.now(HKT)
    return now.astimezone(HKT).strftime("%Y-%m-%d")


def notice_identity(item: dict) -> tuple[str, str]:
    """Deduplicate attachment aliases AND cross-source copies (same as Story)."""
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


def notice_key(item: dict) -> str:
    """Stable published-tracking key: source + pdf_url (matches notify.py)."""
    source = str(item.get("source_site") or "").strip()
    url = str(item.get("pdf_url") or item.get("url") or "").strip()
    return f"{source}\x1f{url}"


def _candidates(cache: dict, today: str) -> list[dict]:
    """Today-only candidates (captured_date == today). Old backlog ignored."""
    items: list[dict] = []
    for section, arr in (cache.get("data") or {}).items():
        if not isinstance(arr, list):
            continue
        for it in arr:
            if not isinstance(it, dict) or it.get("suppress_notifications"):
                continue
            if str(it.get("captured_date") or "")[:10] != today:
                continue
            source_site = str(it.get("source_site") or section).strip()
            if source_site in TOOLS_SOURCES:
                continue
            pdf_url = str(it.get("pdf_url") or "").strip()
            if not pdf_url:
                continue
            # Title is needed for caption, but no enrich fields required.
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
                "key": notice_key({"source_site": source_site, "pdf_url": pdf_url, "url": it.get("url")}),
            })
    items.sort(key=lambda x: (x["date"] or "9999-99-99", x["source_site"], x["title"]))
    return items


def build_queue(cache: dict, state: dict | None, today: str, limit: int | None = None) -> dict:
    state = state or {}
    published: set[str] = set(state.get("published") or [])
    daily_counts: dict = state.get("daily_counts") or {}
    already_today = int(daily_counts.get(today, 0) or 0)
    remaining = max(0, MAX_DAILY_POSTS - already_today)
    cap = min(limit, remaining) if limit and limit > 0 else remaining
    cap = min(cap, MAX_DAILY_POSTS)

    candidates = _candidates(cache, today)
    # Deduplicate by URL/title identity (same as Story).
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    unique: list[dict] = []
    for item in candidates:
        url_key, title_key = notice_identity(item)
        if (url_key and url_key in seen_urls) or (title_key and title_key in seen_titles):
            continue
        seen_urls.add(url_key)
        seen_titles.add(title_key)
        unique.append(item)

    backlog = [it for it in unique if it["key"] not in published]
    picked = backlog[:cap]
    generated = datetime.now(HKT).astimezone(HKT)
    return {
        "version": 1,
        "today": today,
        "generated_at": generated.strftime("%Y-%m-%d %H:%M:%S %z"),
        "cache_last_updated": cache.get("last_updated") or "",
        "candidate_count": len(unique),
        "backlog_count": len(backlog),
        "already_published_today": already_today,
        "remaining_today": remaining,
        "count": len(picked),
        "items": picked,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 PDF POST 清單 pdf-post-queue.json")
    ap.add_argument("--cache", default="cache.json", help="cache.json 路徑")
    ap.add_argument("--state", default=None, help="Supabase state JSON 路徑（已發佈 ID 清單）")
    ap.add_argument("--out", default="pdf-post-queue.json", help="輸出路徑")
    ap.add_argument("--limit", type=int, default=0, help="最多幾多張；預設 0＝今日剩餘上限（最多 20）")
    ap.add_argument("--today", default=None, help="覆寫『今日』（YYYY-MM-DD，測試用）")
    args = ap.parse_args(argv)

    cache = json.loads(Path(args.cache).read_text(encoding="utf-8"))
    state = None
    if args.state:
        try:
            state = json.loads(Path(args.state).read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {"published": [], "daily_counts": {}}
    today = args.today or today_hkt()
    queue = build_queue(cache, state, today, args.limit or None)
    Path(args.out).write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PDF POST queue: {queue['count']} picked, backlog {queue['backlog_count']}, "
          f"already today {queue['already_published_today']}, remaining {queue['remaining_today']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
