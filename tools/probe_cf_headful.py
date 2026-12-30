#!/usr/bin/env python3
"""探測：本機 headless vs headful Chromium 過唔過到 scout.org.hk 嘅 Cloudflare 挑戰。

背景（2026-12-30）：總會全站 Cloudflare 開到最強（SCOUTSHOP 被巴西 IP 攻擊之後），
雲端出口（GitHub Actions／Vercel／Supabase）全部 403「Just a moment...」，第三方
reader（r.jina.ai）都係同一頁。唯一仲行嘅出口係用家本機（住宅 IP），但現有
`tools/cache_pdf_local.py` 層4 同 `tools/render_pdf_stories.py` 嘅 Playwright 路徑
一律 `headless=True` —— Cloudflare 認得 headless，所以過唔到。

呢個 probe 就係用返「人開瀏覽器」嘅方式試：
  * headless（現狀，預期失敗）
  * headful（新 profile，預期過）
  * headful ＋ 你部機 Chrome 嘅 profile（`--profile`，帶埋你之前開過 scout.org.hk
    嘅 cf_clearance cookie，最似真人）

用法（喺本機跑，唔使入 GitHub）：
    python tools/probe_cf_headful.py
    python tools/probe_cf_headful.py --headless-only
    python tools/probe_cf_headful.py --profile "C:\\Users\\<你>\\AppData\\Local\\Google\\Chrome\\User Data"
    python tools/probe_cf_headful.py --url "https://scout.org.hk/uploads/tc/circulars/27048/....pdf"

注意：用 `--profile` 之前要閂埋所有 Chrome 視窗（同一個 user-data-dir 唔可以兩個
process 同時用）。headful 需要有互動桌面 session（鎖住嘅 Windows 登入 session
通常仲得；完全無桌面就唔得）。
"""
from __future__ import annotations

import argparse
import sys
import time

DEFAULT_URL = "https://scout.org.hk/tc/circulars-forms/circulars/index.html?year=2026&month=12&page=1"
CHALLENGE_HINTS = ("just a moment", "performing security verification", "cf-challenge", "challenge-platform")


def _looks_like_challenge(page) -> bool:
    try:
        title = (page.title() or "").strip()
        body = (page.inner_text("body") or "")[:4000].lower()
    except Exception:
        return True
    hay = (title + "\n" + body).lower()
    return any(hint in hay for hint in CHALLENGE_HINTS)


def probe(url: str, headless: bool, profile: str | None, wait: int) -> dict:
    """回傳 {mode, ok, title, verdict}。ok = 見到真頁面（唔係挑戰頁）。"""
    from playwright.sync_api import sync_playwright

    mode = f"{'headless' if headless else 'headful'}" + (" +profile" if profile else "")
    result = {"mode": mode, "ok": False, "title": "", "verdict": ""}
    with sync_playwright() as p:
        if profile:
            # persistent context：直接開你部機 Chrome 嘅 profile（連 cookies 一齊帶）
            context = p.chromium.launch_persistent_context(
                profile,
                headless=headless,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
                viewport={"width": 1366, "height": 900},
                locale="zh-HK",
            )
            browser = None
        else:
            browser = p.chromium.launch(
                headless=headless,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"],
            )
            context = browser.new_context(
                ignore_https_errors=True,
                viewport={"width": 1366, "height": 900},
                locale="zh-HK",
            )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(30000)
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            # 挑戰係 JS 解緊嘅：唔好 reload（reload 會重置進度），靜靜哋等
            deadline = time.monotonic() + max(10, wait)
            while time.monotonic() < deadline:
                if not _looks_like_challenge(page):
                    break
                page.wait_for_timeout(1000)
            result["title"] = (page.title() or "").strip()
            result["ok"] = not _looks_like_challenge(page)
            result["verdict"] = (
                "✅ 過到 Cloudflare，見到真頁面" if result["ok"]
                else "❌ 仲係挑戰頁（headless 特徵被認到，或者個 IP 被標記）"
            )
        finally:
            try:
                context.close()
            except Exception:
                pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=DEFAULT_URL, help="要試嘅 URL（預設 12 月列表第 1 頁）")
    parser.add_argument("--profile", default="", help="Chrome 嘅 user-data-dir（用返你平時開 scout.org.hk 嗰個 profile）")
    parser.add_argument("--headless-only", action="store_true", help="只試 headless（確認現狀）")
    parser.add_argument("--wait", type=int, default=25, help="等挑戰解幾多秒（預設 25）")
    args = parser.parse_args(argv)

    try:
        import playwright  # noqa: F401
    except ImportError:
        print("playwright 未裝：pip install playwright && playwright install chromium", file=sys.stderr)
        return 2

    modes = [(True, "")]
    if not args.headless_only:
        modes.append((False, ""))
        if args.profile:
            modes.append((False, args.profile))

    print(f"probe {args.url}\n")
    for headless, profile in modes:
        try:
            r = probe(args.url, headless, profile or None, args.wait)
        except Exception as exc:  # 例如冇桌面 session、profile 鎖住
            print(f"[{ 'headless' if headless else 'headful' }{'+profile' if profile else ''}] 跑唔到：{type(exc).__name__}: {exc}\n")
            continue
        print(f"[{r['mode']}] title={r['title'][:60]!r} → {r['verdict']}\n")
    print("如果 headful（或 +profile）過到，下一步就係將 tools/cache_pdf_local.py 同 core.py 嘅")
    print("Playwright 路徑改成可揀 headful（SCOUT_BROWSER_HEADFUL=1）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())