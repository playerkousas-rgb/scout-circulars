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
hkscout-ekr.org 嘅 `?wpdmdl=` 下載連結對舊自定 UA
（scout-circulars-pdf-story/1.0）回 200 + HTML 唔係 PDF，對瀏覽器 UA
就正常返。當嗰條壞 item 唯一霸住 queue，舊版 render 全數失敗 →
exit 1 → publish／state save 全部 skip → checkpoint 永遠唔推進 →
同一條 item 日日重複、一張 Story 都出唔到（2026-12-12 起卡死）。
三道修正：
1. fetch 改用瀏覽器 UA＋Accept application/pdf（好大機會直接修好 ekr）；
2. 失敗分類 permanent（404/410/400、非 PDF 內容、超大檔）versus
   transient（連線、timeout、403/429/5xx）；permanent 嘅 key 寫入
   --failures-out，由 workflow 落 state.failed「park」走，唔再霸 queue；
3. 逐項失敗照舊繼續處理其餘 item，完成迴圈就 exit 0（manifest 一定會寫），
   等 workflow 可以照常 publish 已出到嘅圖同 save state——任何單一壞連結
   都唔可以再令成條 pipeline 停擺。GITHUB_OUTPUT 會寫 rendered_count。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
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

# 2026-12-15：瀏覽器 UA — wpdmdl 下載站對自定 UA 回 HTML 假 200。
FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/pdf,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-HK,en;q=0.9,zh-HK;q=0.8,zh;q=0.7",
}
# 明確死連結／死內容 → park 咗佢，唔好日日重試兼霸住 queue。
PERMANENT_HTTP_CODES = {400, 404, 405, 410, 451}


class FetchError(RuntimeError):
    """Fetch 失敗，帶 permanent/transient 分類（permanent 會被 park）。"""

    def __init__(self, message: str, *, permanent: bool):
        super().__init__(message)
        self.permanent = permanent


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


def fetch_pdf(url: str, timeout: int = 60) -> bytes:
    direct = drive_direct_url(url)
    _p = urlsplit(direct)
    _quoted_path = quote(_p.path, safe="/%:@&=+$,~")
    direct = _p._replace(path=_quoted_path).geturl()
    req = Request(direct, headers=dict(FETCH_HEADERS))
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_PDF_BYTES + 1)
    except HTTPError as exc:
        raise FetchError(
            f"PDF fetch HTTP {exc.code}: {url}",
            permanent=exc.code in PERMANENT_HTTP_CODES,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise FetchError(f"PDF fetch failed: {reason} ({url})", permanent=False) from exc
    if len(data) > MAX_PDF_BYTES:
        raise FetchError(
            f"PDF exceeds {MAX_PDF_BYTES // 1048576}MB cap: {url}", permanent=True
        )
    if not data.startswith(b"%PDF"):
        # 200 + 非 PDF（HTML 中間頁／bot wall）：換過 UA 都係咁就即係死連結。
        raise FetchError(f"Response is not PDF data: {url}", permanent=True)
    return data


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
