#!/usr/bin/env python3
"""Publish PDF POST feed images through Meta's Instagram API.

Trial scope (user 2026-11-28): single-image feed POST per notice, first PDF
page only. No data extraction — caption is minimal (title + detail link +
credit), same shape as index.html shareTextFor without enrich metas.

Gates mirror publish_instagram_stories.py (2026-10-01 9007/2207027 lesson):
  Gate 1  Image must be publicly fetchable (HTTP 200 + JPEG magic + size).
  Gate 2  Container must reach FINISHED before media_publish.
  Gate 3  Dead container rebuilt once (never posted → cannot duplicate).
  Gate 4  media_publish single attempt (only ambiguous call).

Daily cap 20 enforced fail-closed (manifest >20 → refuse before any API call).
Published keys are written to --published-out for the workflow to merge into
Supabase state (backlog carryover).

Required env: INSTAGRAM_USER_ID, INSTAGRAM_ACCESS_TOKEN
Optional: INSTAGRAM_GRAPH_API_BASE, INSTAGRAM_GRAPH_API_VERSION
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit, parse_qs
from urllib.request import Request, urlopen

DEFAULT_API_BASE = "https://graph.facebook.com"
DEFAULT_API_VERSION = "v25.0"
ALLOWED_API_BASES = {
    "https://graph.facebook.com",
    "https://graph.instagram.com",
}
TIMEOUT_SECONDS = 60
STATUS_POLL_INTERVAL_SECONDS = 3.0
STATUS_POLL_TIMEOUT_SECONDS = 120.0
READY_STATUS = "FINISHED"
DEAD_STATUSES = {"ERROR", "EXPIRED"}
PUBLIC_IMAGE_INTERVAL_SECONDS = 3.0
PUBLIC_IMAGE_TIMEOUT_SECONDS = 180.0
PUBLIC_IMAGE_PROBE_BYTES = 4096
JPEG_MAGIC = b"\xff\xd8\xff"
CONTAINER_ATTEMPTS = 2
CONTAINER_RETRY_PAUSE_SECONDS = 10.0
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_DAILY_POSTS = 20
SHARE_CREDIT = "---經 通告圖書館 v5.11 整理 @noscout.system"
DETAIL_BASE = "https://scout-circulars.vercel.app/"


class PublishError(RuntimeError):
    pass


def _config(env: dict[str, str] | None = None) -> tuple[str, str, str, str]:
    env = env or os.environ
    user_id = (env.get("INSTAGRAM_USER_ID") or "").strip()
    token = (env.get("INSTAGRAM_ACCESS_TOKEN") or "").strip()
    api_base = (env.get("INSTAGRAM_GRAPH_API_BASE") or DEFAULT_API_BASE).strip().rstrip("/")
    api_version = (env.get("INSTAGRAM_GRAPH_API_VERSION") or DEFAULT_API_VERSION).strip()
    if not user_id or not re.fullmatch(r"\d+", user_id):
        raise PublishError("INSTAGRAM_USER_ID is missing or is not a numeric Instagram user ID")
    if not token:
        raise PublishError("INSTAGRAM_ACCESS_TOKEN is not configured")
    if api_base not in ALLOWED_API_BASES:
        raise PublishError("INSTAGRAM_GRAPH_API_BASE must be https://graph.facebook.com or https://graph.instagram.com")
    if not re.fullmatch(r"v\d+\.\d+", api_version):
        raise PublishError("INSTAGRAM_GRAPH_API_VERSION must look like v25.0")
    return user_id, token, api_base, api_version


def _parse_json_response(raw: bytes, token: str) -> dict:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PublishError("Meta API returned a non-JSON response") from exc
    if not isinstance(parsed, dict):
        raise PublishError("Meta API returned an unexpected response")
    if isinstance(parsed.get("error"), dict):
        error = parsed["error"]
        message = str(error.get("message") or "Graph API error").replace(token, "[redacted]")
        code = error.get("code")
        suffix = f" (code {code})" if code is not None else ""
        raise PublishError(f"{message}{suffix}")
    return parsed


def _post_graph(edge: str, fields: dict[str, str], *, user_id: str, token: str,
                api_base: str, api_version: str) -> dict:
    url = f"{api_base}/{api_version}/{user_id}/{edge}"
    data = urlencode(fields).encode("utf-8")
    request = Request(url, data=data,
                      headers={"Authorization": f"Bearer {token}",
                               "Content-Type": "application/x-www-form-urlencoded",
                               "User-Agent": "scout-circulars-instagram-post/1.0"},
                      method="POST")
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return _parse_json_response(response.read(), token)
    except HTTPError as exc:
        body = exc.read(2048).decode("utf-8", errors="replace").replace(token, "[redacted]")
        detail = body[:1000] if body else str(exc.reason)
        raise PublishError(f"Meta API HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        reason = str(exc.reason).replace(token, "[redacted]")
        raise PublishError(f"Meta API connection failed: {reason}") from exc


def _get_graph(node: str, params: dict[str, str], *, token: str,
               api_base: str, api_version: str) -> dict:
    url = f"{api_base}/{api_version}/{node}?{urlencode(params)}"
    request = Request(url, headers={"Authorization": f"Bearer {token}",
                                    "User-Agent": "scout-circulars-instagram-post/1.0"}, method="GET")
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return _parse_json_response(response.read(), token)
    except HTTPError as exc:
        body = exc.read(2048).decode("utf-8", errors="replace").replace(token, "[redacted]")
        detail = body[:1000] if body else str(exc.reason)
        raise PublishError(f"Meta API HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        reason = str(exc.reason).replace(token, "[redacted]")
        raise PublishError(f"Meta API connection failed: {reason}") from exc


def _probe_public_image(url: str) -> tuple[int, bytes, str, int]:
    request = Request(url, headers={"User-Agent": "scout-circulars-instagram-post/1.0",
                                    "Accept": "image/jpeg",
                                    "Range": f"bytes=0-{PUBLIC_IMAGE_PROBE_BYTES - 1}"}, method="GET")
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        status = int(getattr(response, "status", 0) or response.getcode() or 0)
        head = response.read(PUBLIC_IMAGE_PROBE_BYTES)
        headers = getattr(response, "headers", None)
        ctype = (headers.get("Content-Type") or "") if headers else ""
        raw_range = (headers.get("Content-Range") or "") if headers else ""
        total = 0
        if "/" in raw_range:
            tail = raw_range.rsplit("/", 1)[-1].strip()
            if tail.isdigit():
                total = int(tail)
        elif headers is not None and str(headers.get("Content-Length") or "").isdigit():
            total = int(headers.get("Content-Length"))
        return status, head, ctype, total


def _wait_until_public(url: str, expected_bytes: int, *, sleep=None, monotonic=None) -> float:
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic
    started = monotonic()
    deadline = started + PUBLIC_IMAGE_TIMEOUT_SECONDS
    last_problem = "not attempted"
    while True:
        try:
            status, head, ctype, total = _probe_public_image(url)
            if status not in (200, 206):
                last_problem = f"HTTP {status}"
            elif not head.startswith(JPEG_MAGIC):
                last_problem = "response is not JPEG data"
            elif ctype and not ctype.lower().startswith(("image/jpeg", "image/jpg")):
                last_problem = f"unexpected Content-Type {ctype!r}"
            elif expected_bytes and total and total != expected_bytes:
                last_problem = f"size mismatch (public {total} vs local {expected_bytes})"
            else:
                return monotonic() - started
        except HTTPError as exc:
            last_problem = f"HTTP {exc.code}"
        except URLError as exc:
            last_problem = f"connection failed: {exc.reason}"
        if monotonic() >= deadline:
            raise PublishError(f"Post image is not publicly fetchable after {int(PUBLIC_IMAGE_TIMEOUT_SECONDS)}s ({last_problem}): {url}")
        sleep(PUBLIC_IMAGE_INTERVAL_SECONDS)


def _wait_until_finished(creation_id: str, *, token: str, api_base: str, api_version: str, sleep=None, monotonic=None) -> str:
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic
    deadline = monotonic() + STATUS_POLL_TIMEOUT_SECONDS
    status_code = ""
    while True:
        payload = _get_graph(creation_id, {"fields": "status_code,status"}, token=token, api_base=api_base, api_version=api_version)
        status_code = str(payload.get("status_code") or "").strip().upper()
        detail = str(payload.get("status") or "").strip()
        if status_code == READY_STATUS:
            return status_code
        if status_code in DEAD_STATUSES:
            raise PublishError(f"Media container {status_code}: {detail or 'Meta gave no status detail'}")
        if monotonic() >= deadline:
            raise PublishError(f"Media container still {status_code or 'UNKNOWN'} after {int(STATUS_POLL_TIMEOUT_SECONDS)}s" + (f": {detail}" if detail else ""))
        sleep(STATUS_POLL_INTERVAL_SECONDS)


def _image_url(base_url: str, filename: str) -> str:
    parsed = urlsplit(base_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise PublishError("Post image base URL must be a public HTTPS URL without query or fragment")
    if parsed.username or parsed.password:
        raise PublishError("Post image base URL must not contain credentials")
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.jpg", filename, flags=re.IGNORECASE):
        raise PublishError(f"Manifest has an invalid JPEG filename: {filename!r}")
    return base_url.rstrip("/") + "/" + quote(filename, safe="")


def caption_for(item: dict) -> str:
    """Minimal caption (no enrich): title line + detail link + credit."""
    source = str(item.get("source_site") or "").strip()
    title = str(item.get("title") or "未命名通告").strip().replace("\n", " ")
    nid = str(item.get("notice_id") or "").strip()
    detail = f"{DETAIL_BASE}?n={nid}" if re.fullmatch(r"[a-f0-9]{16}", nid) else str(item.get("pdf_url") or "")
    lines = [f"【{source}】{title}" if source else title]
    if detail:
        lines.append(f"詳情：{detail}")
    lines.append(SHARE_CREDIT)
    return "\n".join(lines)


def _manifest_items(manifest_path: Path) -> list[dict]:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PublishError(f"Cannot read Post manifest: {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list):
        raise PublishError("Post manifest has no items list")
    items = manifest["items"]
    if len(items) > MAX_DAILY_POSTS:
        raise PublishError(f"Post manifest exceeds hard limit of {MAX_DAILY_POSTS} notices")
    seen_titles, seen_urls = set(), set()
    for item in items:
        if not isinstance(item, dict):
            raise PublishError("Manifest item is not an object")
        title = re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(item.get("title") or "")).casefold())
        url = str(item.get("pdf_url") or item.get("url") or "")
        if url:
            parsed = urlsplit(url)
            drive = re.search(r"/file/d/([\w-]+)", parsed.path)
            drive_id = parse_qs(parsed.query).get("id", [""])[0]
            if parsed.hostname in {"drive.google.com", "docs.google.com"} and (drive or drive_id):
                url = "drive:" + (drive.group(1) if drive else drive_id)
            else:
                url = (parsed.hostname or "").removeprefix("www.") + parsed.path.lower() + ("?" + parsed.query if parsed.query else "")
        if (title and title in seen_titles) or (url and url in seen_urls):
            raise PublishError("Post manifest contains duplicate notices")
        seen_titles.add(title)
        seen_urls.add(url)
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise PublishError(f"Manifest item {index + 1} is not an object")
        filename = str(item.get("instagram_file") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.jpg", filename, flags=re.IGNORECASE):
            raise PublishError(f"Manifest item {index + 1} has no valid instagram_file JPEG")
        local_file = manifest_path.parent / filename
        if not local_file.is_file():
            raise PublishError(f"Manifest JPEG is missing: {filename}")
        size = local_file.stat().st_size
        if not size:
            raise PublishError(f"Manifest JPEG is empty: {filename}")
        if size > MAX_IMAGE_BYTES:
            raise PublishError(f"Post image {filename} is {size / 1048576:.1f}MB, over Meta's {MAX_IMAGE_BYTES // 1048576}MB limit")
        if not str(item.get("title") or "").strip():
            raise PublishError(f"Manifest item {index + 1} has no title")
    return items


def publish_manifest(manifest_path: Path, base_url: str, published_out: Path | None = None,
                     env: dict[str, str] | None = None, sleep=None) -> tuple[int, int]:
    items = _manifest_items(manifest_path)
    if not items:
        print("No eligible Post images; nothing to publish.")
        if published_out:
            published_out.write_text(json.dumps({"published_keys": []}, ensure_ascii=False), encoding="utf-8")
        return 0, 0

    user_id, token, api_base, api_version = _config(env)
    urls = [_image_url(base_url, str(item["instagram_file"])) for item in items]
    published = 0
    failures = 0
    published_keys: list[str] = []

    for item, image_url in zip(items, urls):
        title = str(item.get("title") or "(untitled)").replace("\n", " ")[:100]
        local_bytes = (manifest_path.parent / str(item["instagram_file"])).stat().st_size
        try:
            public_after = _wait_until_public(image_url, local_bytes, sleep=sleep)
            creation_id = ""
            ready_after = 0.0
            for attempt in range(1, CONTAINER_ATTEMPTS + 1):
                try:
                    container = _post_graph("media", {"image_url": image_url, "media_type": "IMAGE", "caption": caption_for(item)},
                                            user_id=user_id, token=token, api_base=api_base, api_version=api_version)
                    creation_id = str(container.get("id") or "")
                    if not creation_id:
                        raise PublishError("Meta API did not return a media container ID")
                    wait_started = time.monotonic()
                    _wait_until_finished(creation_id, token=token, api_base=api_base, api_version=api_version, sleep=sleep)
                    ready_after = time.monotonic() - wait_started
                    break
                except PublishError as exc:
                    if attempt >= CONTAINER_ATTEMPTS:
                        raise
                    print(f"⚠️ Container attempt {attempt}/{CONTAINER_ATTEMPTS} unusable for {title}: {exc} — rebuilding (nothing posted).", file=sys.stderr)
                    (sleep or time.sleep)(CONTAINER_RETRY_PAUSE_SECONDS)

            result = _post_graph("media_publish", {"creation_id": creation_id}, user_id=user_id, token=token, api_base=api_base, api_version=api_version)
            media_id = str(result.get("id") or "")
            if not media_id:
                raise PublishError("Meta API did not return a published media ID")
            published += 1
            key = str(item.get("key") or "")
            if key:
                published_keys.append(key)
            print(f"✅ Published Post {published}/{len(items)}: {title} (media {media_id}, image live in {public_after:.1f}s, container ready in {ready_after:.1f}s)")
        except PublishError as exc:
            failures += 1
            print(f"❌ Post failed: {title}: {exc}", file=sys.stderr)

    if published_out:
        published_out.write_text(json.dumps({"published_keys": published_keys}, ensure_ascii=False), encoding="utf-8")
    print(f"Post publish summary: {published} published, {failures} failed.")
    return published, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish all JPEG feed Posts in a manifest via Meta Graph API")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--base-url", required=True, help="public HTTPS directory containing the manifest's JPEGs")
    parser.add_argument("--published-out", type=Path, help="write published keys JSON for Supabase state merge")
    args = parser.parse_args(argv)
    try:
        _, failures = publish_manifest(args.manifest, args.base_url, args.published_out)
    except PublishError as exc:
        print(f"❌ Instagram Post publishing stopped: {exc}", file=sys.stderr)
        return 2
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
