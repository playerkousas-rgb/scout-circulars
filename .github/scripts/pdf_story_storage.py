#!/usr/bin/env python3
"""PDF Story temporary JPEG storage + pending carryover state.

Uses existing Actions SUPABASE_URL/SUPABASE_SERVICE_KEY. Images live in
scout-pdf-story-temp bucket under a unique run prefix (deleted after
confirmed success; failures expire via cleanup). State lives at
pdf-story-state.json in the same bucket (never cleaned up): pending
queue carries over to tomorrow if today's 20/day cap is hit (user
2026-11-29: 怕觸 IG 上限就暫存明天先上).

State shape: {"pending": [...], "published": ["source\\x1furl", ...],
              "daily_counts": {"YYYY-MM-DD": n}}
"""
import argparse
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote

BUCKET = 'scout-pdf-story-temp'
STATE_PATH = 'pdf-story-state.json'


def request(method, path, payload=None, mime='application/json'):
    base = os.environ['SUPABASE_URL'].rstrip('/')
    if not base.startswith('https://'):
        raise ValueError('SUPABASE_URL must use HTTPS')
    key = os.environ['SUPABASE_SERVICE_KEY']
    data = payload if isinstance(payload, bytes) else (json.dumps(payload).encode() if payload is not None else None)
    req = Request(base + '/storage/v1/' + path, data=data, method=method,
                  headers={'Authorization': 'Bearer ' + key, 'apikey': key,
                           'Content-Type': mime, 'Cache-Control': 'max-age=60'})
    try:
        with urlopen(req, timeout=60) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except HTTPError as exc:
        raise RuntimeError(f'PDF Story storage {method} failed: HTTP {exc.code}') from None


def ensure_bucket():
    buckets = request('GET', 'bucket')
    existing = next((b for b in buckets if b['id'] == BUCKET), None)
    if existing:
        if not existing.get('public'):
            raise RuntimeError('PDF Story bucket must be public for Meta image fetches')
        return
    request('POST', 'bucket', {'id': BUCKET, 'name': BUCKET, 'public': True,
                              'file_size_limit': 8388608,
                              'allowed_mime_types': ['image/jpeg', 'application/json']})


def list_objects(prefix):
    result = []
    while True:
        page = request('POST', f'object/list/{BUCKET}',
                       {'prefix': prefix, 'limit': 100, 'offset': len(result),
                        'sortBy': {'column': 'name', 'order': 'asc'}})
        result.extend(page)
        if len(page) < 100:
            return result


def remove(prefix):
    if not re.fullmatch(r'\d{8}T\d{6}Z-[A-Za-z0-9-]+', prefix):
        raise ValueError('Invalid temporary run prefix')
    paths = [prefix + '/' + o['name'] for o in list_objects(prefix) if o.get('id')]
    for start in range(0, len(paths), 100):
        request('DELETE', f'object/{BUCKET}', {'prefixes': paths[start:start+100]})


def cleanup():
    ensure_bucket()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    for folder in list_objects(''):
        name = folder['name']
        if name == STATE_PATH:
            continue
        if re.fullmatch(r'\d{8}T\d{6}Z-[A-Za-z0-9-]+', name):
            created = datetime.strptime(name[:16], '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
            if created < cutoff:
                remove(name)


def upload(manifest):
    cleanup()
    prefix = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + os.environ['GITHUB_RUN_ID'] + '-' + os.environ.get('GITHUB_RUN_ATTEMPT', '1')
    doc = json.loads(manifest.read_text(encoding='utf-8'))
    for item in doc['items']:
        name = item['instagram_file']
        if Path(name).name != name or not name.endswith('.jpg'):
            raise ValueError('Only manifest JPEG basenames may be uploaded')
        raw = (manifest.parent / name).read_bytes()
        if not raw.startswith(b'\xff\xd8\xff') or len(raw) > 8388608:
            raise ValueError('Invalid or oversized JPEG')
        request('POST', f'object/{BUCKET}/{prefix}/{quote(name)}', raw, 'image/jpeg')
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        out.write(f'prefix={prefix}\n')
        out.write(f'base_url={os.environ["SUPABASE_URL"].rstrip("/")}/storage/v1/object/public/{BUCKET}/{prefix}/\n')


def download_state(out_path):
    ensure_bucket()
    base = os.environ['SUPABASE_URL'].rstrip('/')
    key = os.environ['SUPABASE_SERVICE_KEY']
    url = f'{base}/storage/v1/object/public/{BUCKET}/{STATE_PATH}'
    req = Request(url, headers={'Authorization': 'Bearer ' + key, 'apikey': key}, method='GET')
    try:
        with urlopen(req, timeout=60) as r:
            raw = r.read()
        Path(out_path).write_bytes(raw)
    except HTTPError as exc:
        # Supabase Storage versions have returned either HTTP 404 or HTTP 400
        # for a missing object. Treat only an explicit not-found response as
        # an empty first-run state; other 400s must remain visible failures.
        body = exc.read(2048).decode('utf-8', errors='replace')
        detail = body[:1000]
        not_found = exc.code == 404
        if exc.code == 400:
            try:
                error = json.loads(body)
            except (json.JSONDecodeError, TypeError):
                error = {}
            message = ' '.join(str(error.get(key) or '') for key in ('statusCode', 'error', 'message')).lower()
            not_found = ('404' in message or 'not found' in message or 'does not exist' in message)
        if not_found:
            Path(out_path).write_text(json.dumps({'pending': [], 'published': [], 'daily_counts': {}}), encoding='utf-8')
            print(f'No existing PDF Story state (Storage HTTP {exc.code}); starting fresh.')
            return
        raise RuntimeError(f'PDF Story state download failed: HTTP {exc.code}: {detail}') from None


def upload_state(state_path):
    ensure_bucket()
    raw = Path(state_path).read_bytes()
    try:
        request('POST', f'object/{BUCKET}/{STATE_PATH}', raw, 'application/json')
    except RuntimeError:
        base = os.environ['SUPABASE_URL'].rstrip('/')
        key = os.environ['SUPABASE_SERVICE_KEY']
        req = Request(base + f'/storage/v1/object/{BUCKET}/{STATE_PATH}', data=raw, method='PUT',
                      headers={'Authorization': 'Bearer ' + key, 'apikey': key,
                               'Content-Type': 'application/json'})
        try:
            with urlopen(req, timeout=60):
                pass
        except HTTPError as exc:
            raise RuntimeError(f'PDF Story state upload failed: HTTP {exc.code}') from None


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['upload', 'cleanup', 'remove', 'download-state', 'upload-state'])
    p.add_argument('--manifest', type=Path)
    p.add_argument('--prefix')
    p.add_argument('--state', type=Path)
    a = p.parse_args()
    try:
        if a.command == 'upload':
            upload(a.manifest)
        elif a.command == 'remove':
            remove(a.prefix)
        elif a.command == 'cleanup':
            cleanup()
        elif a.command == 'download-state':
            download_state(a.state)
        else:
            upload_state(a.state)
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        raise SystemExit(f'PDF Story storage failed: {exc}')
