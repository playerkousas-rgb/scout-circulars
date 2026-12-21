#!/usr/bin/env python3
"""本機 PDF cache 上載（Track2 第一級） — 2026-12-19。

背景：scout.org.hk 嘅 Cloudflare Managed Challenge 封死所有雲端
出口（GitHub Actions／Vercel／Supabase 全 403 + headless 解唔到
挑戰），只有用家本機（乾淨 IP）拎到 PDF。

本工具喺用家本機做一步：
  1. 下載 pdf-story-state.json，再用 pdf_story_queue 生成「將會被
     嘗試」全集 pending_all（missed + 今日新 notice + state pending）；
  2. 逐條本機 fetch PDF（瀏覽器 UA chain）→ 校 %PDF（已在 cache 跳過）；
  3. 上載去 scout-pdf-story-temp bucket 嘅 pdf-cache/ 前綴
     （sha1(pdf_url).pdf —— 同 tools/render_pdf_stories.py 嘅
     layer-0 同一 path，用 render 模組函數保證一致）。

之後 CI render 第一件事命中 cache → 完全跳過 CF 鏈 → 出 post。

自動化：local_scrape.py（05:00 排程）完成後自動跑本工具 ——
補貨失敗唔改 scrape exit code，結果入 logs/scrape.log。
手動用法：雙擊 run-local-cache-pdfs.bat，或 python tools/cache_pdf_local.py
環境：倉根 .env（SUPABASE_URL + SUPABASE_SERVICE_KEY，見
.env.example；唔好貼入 chat）或已 export 嘅 env。
本機需要直連到 scout.org.hk（瀏覽器開到嗰啲 PDF 即得）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / ".github" / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "tools"))
sys.path.insert(0, str(REPO_ROOT))

import pdf_story_queue  # noqa: E402  queue builder（pending_all 全集）
import pdf_story_storage as storage  # noqa: E402  現成 download_state／request
import render_pdf_stories as render  # noqa: E402  共用 pdf_cache_object_path


def load_dotenv(path: Path) -> None:
    """極簡 .env 載入（KEY=VALUE；已存在嘅 env 優先，唔覆蓋）。"""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def fetch_local(url: str) -> bytes | None:
    """本機 fetch（乾淨 IP）：UA chain 逐個試，攞到 %PDF 先算得。"""
    last = "?"
    for headers in render.FETCH_HEADER_SETS:
        try:
            req = Request(url, headers=dict(headers), method="GET")
            with urlopen(req, timeout=45) as resp:
                data = resp.read(render.MAX_PDF_BYTES + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            last = f"{type(exc).__name__}: {exc}"
            continue
        if data.startswith(b"%PDF") and len(data) <= render.MAX_PDF_BYTES:
            return data
        last = f"non-PDF ({len(data)}B)"
    print(f"  x fetch failed: {last}")
    return None


def already_cached(object_path: str) -> bool:
    """Public 物件已存在且係 PDF？（重跑免重複上載）"""
    base = os.environ["SUPABASE_URL"].rstrip("/")
    url = f"{base}/storage/v1/object/public/{render.PDF_CACHE_BUCKET}/{object_path}"
    try:
        with urlopen(
            Request(url, headers={"User-Agent": "cache-check/1.0"}), timeout=30
        ) as resp:
            head = resp.read(4)
        return head.startswith(b"%PDF")
    except Exception:
        return False


def put_cache(object_path: str, data: bytes) -> str | None:
    """上載去 storage（service key）。返回 None=成功、否則錯誤字串。"""
    try:
        storage.request(
            "POST",
            f"object/{render.PDF_CACHE_BUCKET}/{object_path}",
            data,
            "application/pdf",
        )
        return None
    except RuntimeError as exc:
        if "HTTP 409" in str(exc):
            return None  # 已存在（重跑／race）＝當成功
        return str(exc)


def collect_candidates(
    state: dict, queue_items: list[dict] | None = None
) -> list[dict]:
    """候選全集：queue pending_all（missed+今日新+pending）∪ state pending。

    以 pdf_url 去重（queue 一邊行先 —— 佢係「將會被嘗試」嘅權威名單）；
    兩邊都要過 failed（parked）名單；冇 pdf_url 嘅唔入。
    """
    failed_keys = {str(k) for k in (state.get("failed") or []) if str(k).strip()}
    by_url: dict[str, dict] = {}
    for item in list(queue_items or []) + list(state.get("pending") or []):
        url = str(item.get("pdf_url") or "").strip()
        key = str(item.get("key") or "")
        if not url or key in failed_keys:
            continue
        by_url.setdefault(url, item)
    return list(by_url.values())


def build_queue_items(state_path: Path, cache_path: Path | None = None) -> list[dict]:
    """用 pdf_story_queue 生成「將會被嘗試」嘅全集（pending_all）。

    讀本地 cache.json（05:00 scrape 完最新）+ 已下載 state；builder 係
    stdlib only、冇 network。佢可能改寫 state 檔（checkpoint）—— 呢度
    用嘅係用完即棄 temp 檔，永唔上傳，雲端 state 唔會被掂到。
    失敗 → 返 []（只補 state pending），唔炸。
    """
    cache_path = cache_path or (REPO_ROOT / "cache.json")
    out_path = state_path.with_name("pdf-story-queue.json")
    try:
        rc = pdf_story_queue.main(
            [
                "--cache", str(cache_path),
                "--state", str(state_path),
                "--out", str(out_path),
            ]
        )
    except (OSError, ValueError) as exc:
        print(
            f"⚠️ queue build unavailable ({type(exc).__name__}: {exc})"
            " — 只補 state pending"
        )
        return []
    if rc != 0 or not out_path.is_file():
        return []
    try:
        doc = json.loads(out_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(doc.get("pending_all") or [])


def main() -> int:
    load_dotenv(REPO_ROOT / ".env")
    missing = [
        k for k in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY") if not os.environ.get(k)
    ]
    if missing:
        print(f"❌ .env 缺 {', '.join(missing)} — 見 .env.example（唔好貼入 chat）")
        return 2

    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / "pdf-story-state.json"
        storage.download_state(str(state_path))
        state = json.loads(state_path.read_text(encoding="utf-8"))
        # queue pending_all = missed + 今日新 notice + state pending 全集
        # → 當日新通告都即刻補，冇一日 lag；builder 失敗就只補 state pending。
        queue_items = build_queue_items(state_path)

    pending = collect_candidates(state, queue_items)
    if not pending:
        print("✅ 冇候選 PDF（state pending 同 queue 都空）— 唔使上載。")
        return 0

    print(f"候選 PDF：{len(pending)} 條（queue ∪ state pending）— 開始本機 fetch + 上載")
    ok = skip = 0
    failed: list[str] = []
    for item in pending:
        url = str(item["pdf_url"]).strip()
        title = str(item.get("title") or url)[:60]
        object_path = render.pdf_cache_object_path(url)
        print(f"→ {title}")
        if already_cached(object_path):
            print("   = 已在 cache")
            skip += 1
            continue
        data = fetch_local(url)
        if data is None:
            failed.append(url)
            continue
        err = put_cache(object_path, data)
        if err:
            print(f"  x upload failed: {err}")
            failed.append(url)
            continue
        print(f"   + cached {len(data)}B -> {object_path}")
        ok += 1

    print(f"\n結果：新上載 {ok}、已在 cache {skip}、失敗 {len(failed)}")
    if failed:
        print("失敗清單（本機都拎唔到 = 出口都有問題，貼呢段俾 agent）：")
        for url in failed:
            print(f"  - {url}")
        return 1
    print("跟住：去 Actions 跑 ig-pdf-story（tick publish）→ 出 post。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
