#!/usr/bin/env python3
"""本機 PDF cache 上載（Track2 第一級） — 2026-12-19。

背景：scout.org.hk 嘅 Cloudflare Managed Challenge 封死所有雲端
出口（GitHub Actions／Vercel／Supabase 全 403 + headless 解唔到
挑戰），只有用家本機（乾淨 IP）拎到 PDF。

本工具喺用家本機做一步：
  1. 下載 pdf-story-state.json 攞 pending 清單（已在 cache 嘅跳過）；
  2. 逐條本機 fetch PDF（瀏覽器 UA chain）→ 校 %PDF；
  3. 上載去 scout-pdf-story-temp bucket 嘅 pdf-cache/ 前綴
     （sha1(pdf_url).pdf —— 同 tools/render_pdf_stories.py 嘅
     layer-0 同一 path，用 render 模組函數保證一致）。

之後 CI render 第一件事命中 cache → 完全跳過 CF 鏈 → 出 post。

用法：雙擊 run-local-cache-pdfs.bat，或 python tools/cache_pdf_local.py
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


def collect_pending(state: dict) -> list[dict]:
    """pending 入面有 pdf_url、且唔喺 failed（parked）名單嘅條目。"""
    failed_keys = set(state.get("failed") or [])
    return [
        p
        for p in (state.get("pending") or [])
        if str(p.get("pdf_url") or "").strip()
        and str(p.get("key") or "") not in failed_keys
    ]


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

    pending = collect_pending(state)
    if not pending:
        print("✅ state 入面冇 pending PDF — 唔使上載。")
        return 0

    print(f"pending PDF：{len(pending)} 條 — 開始本機 fetch + 上載")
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
