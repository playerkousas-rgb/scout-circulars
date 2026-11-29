#!/usr/bin/env python3
"""PDF POST 出圖：PyMuPDF render PDF 第一頁 → 1080×1350 JPEG (IG feed 4:5).

Trial scope (user 2026-11-28): first page only, single-image POST per notice.
No data extraction, no QR, no footer credit — clean original page on white
canvas, contain-fit (same as index.html igPostLayout feed mode: POSTER_W=1080,
POSTER_H=1350, bandH=0, showBand=false).

Needs: pip install PyMuPDF pillow
CLI: --queue pdf-post-queue.json --out output
產物：output/<today>/NN_<hash>.jpg + manifest.json

Drive URLs (drive.google.com/file/d/ID/view) are converted to direct
download (uc?export=download&id=ID). Other URLs are fetched as-is.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

W, H = 1080, 1350  # IG feed 4:5 (index.html POSTER_W / POSTER_H)
RENDER_ZOOM = 3.0  # ~200dpi for A4 (PDF_IMAGE_WIDTH=1654 in index.html)
MAX_PDF_BYTES = 20 * 1024 * 1024  # 20MB cap (same as pdf_proxy local-draw max)
JPEG_QUALITY = 92

# FNV-1a 64-bit (same as notify.py / index.html notificationNoticeId)
def notice_id(source_site: str, pdf_url: str) -> str:
    value = f"{source_site}\x1f{pdf_url}".encode("utf-8")
    hashed = 0xCBF29CE484222325
    for byte in value:
        hashed ^= byte
        hashed = (hashed * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{hashed:016x}"


def drive_direct_url(url: str) -> str:
    """Convert Drive view URL to direct download; pass through others."""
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
    # Quote non-ASCII path (e.g. Chinese filenames) for urlopen.
    from urllib.parse import quote as _quote
    _p = urlsplit(direct)
    _quoted_path = _quote(_p.path, safe="/%:@&=+$,~")
    direct = _p._replace(path=_quoted_path).geturl()
    req = Request(direct, headers={"User-Agent": "scout-circulars-pdf-post/1.0"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_PDF_BYTES + 1)
    except HTTPError as exc:
        raise RuntimeError(f"PDF fetch HTTP {exc.code}: {url}") from exc
    except URLError as exc:
        raise RuntimeError(f"PDF fetch failed: {exc.reason} ({url})") from exc
    if len(data) > MAX_PDF_BYTES:
        raise RuntimeError(f"PDF exceeds {MAX_PDF_BYTES // 1048576}MB cap: {url}")
    if not data.startswith(b"%PDF"):
        raise RuntimeError(f"Response is not PDF data: {url}")
    return data


def render_first_page_jpeg(pdf_bytes: bytes) -> bytes:
    """Render PDF page 1 to 1080×1350 white-canvas JPEG (contain-fit)."""
    import fitz  # PyMuPDF
    from PIL import Image

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        if doc.page_count < 1:
            raise RuntimeError("PDF has no pages")
        page = doc.load_page(0)
        # Render at zoom for sharp text (cap to avoid huge memory).
        pix = page.get_pixmap(matrix=fitz.Matrix(RENDER_ZOOM, RENDER_ZOOM), alpha=False)
        page_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()

    # Contain-fit onto white 1080×1350 (same as igPostFitRect).
    scale = min(W / page_img.width, H / page_img.height)
    w = max(1, round(page_img.width * scale))
    h = max(1, round(page_img.height * scale))
    resized = page_img.resize((w, h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    canvas.paste(resized, ((W - w) // 2, (H - h) // 2))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


def safe_stem(item: dict) -> str:
    raw = f"{item.get('source_site', '')}\x1f{item.get('pdf_url', '')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Render PDF POST first-page JPEGs")
    ap.add_argument("--queue", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--limit", type=int, default=0, help="最多幾多張；0=全部 queue")
    args = ap.parse_args(argv)

    queue = json.loads(args.queue.read_text(encoding="utf-8"))
    items = queue.get("items") or []
    if args.limit and args.limit > 0:
        items = items[: args.limit]
    today = queue.get("today") or "unknown"
    out_dir = args.out / today
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_items: list[dict] = []
    failures: list[str] = []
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
        except Exception as exc:  # noqa: BLE001 — one bad PDF must not kill the batch
            failures.append(f"{title}: {exc}")
            print(f"❌ {idx}/{len(items)}: {title}: {exc}", file=sys.stderr)

    manifest = {
        "version": 1,
        "today": today,
        "generated_at": queue.get("generated_at", ""),
        "count": len(manifest_items),
        "items": manifest_items,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Rendered {len(manifest_items)} JPEGs, {len(failures)} failed → {out_dir}")
    if failures:
        print("Failures:", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
    return 1 if failures and not manifest_items else 0


if __name__ == "__main__":
    raise SystemExit(main())
