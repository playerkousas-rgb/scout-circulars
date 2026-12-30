#!/usr/bin/env python3
"""Local scheduled scraper: latest data in, finite backup out, no code commits.

Runs from the .bat logging wrapper. A conflicting data writer is never
force-overwritten. Failed publication keeps a local dated rescue snapshot.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
import sys

import data_snapshot


def run(*args):
    subprocess.run(args, check=True)


def backup():
    now = datetime.now(timezone.utc)
    folder = Path('logs/data-backups') / now.strftime('%Y%m%dT%H%M%S%fZ')
    folder.mkdir(parents=True)
    for name in data_snapshot.FILES:
        if Path(name).exists():
            shutil.copy2(name, folder / name)
    cutoff = now.timestamp() - timedelta(days=30).total_seconds()
    for old in folder.parent.iterdir():
        if old.is_dir() and old.stat().st_mtime < cutoff:
            shutil.rmtree(old)
    print(f'Rescue snapshot saved: {folder}', flush=True)


def main():
    # Keep source self-updating, but never stage/commit/push source or user edits.
    # Abort rather than rewriting local work; data leftovers are backed up first.
    backup()
    run('git', 'restore', '--staged', '--', *data_snapshot.FILES)
    run('git', 'restore', '--', *data_snapshot.FILES)
    run('git', 'pull', '--ff-only', 'origin', 'main')
    data_snapshot.load()  # Fail closed on network errors; never overwrite live from stale data.
    try:
        # 總會「通告提示服務」電郵 → cache/enrich（2026-12-30）。未設定
        # HQ_EMAIL_SHEET_CSV 就靜靜略過；攞唔到 CSV 只警告（唔 --strict），
        # 唔會令本機補抓失敗。core.py 重建 cache 時由 merge_reviewed_backfills
        # 保留返（backfilled_at ＋ suppress_notifications）。
        run(sys.executable, 'tools/ingest_email_notices.py')
        run(sys.executable, 'core.py', '--force')
        try:
            run(sys.executable, 'tools/scrape_appstore.py')
        except subprocess.CalledProcessError:
            print('App Store unavailable; continuing PDF enrichment.', flush=True)
        run(sys.executable, 'enrich.py', '--verbose', '--apply-title-fixes')
        run(sys.executable, 'tools/apply_notice_corrections.py')
    finally:
        backup()  # Also preserve partial results for recovery; never auto-publish a failed run.
    data_snapshot.publish()

    # Track2 auto-replenish (2026-12-19): push pending/queued PDFs into the
    # Supabase cache from this machine's clean IP, so the 12:00 HKT schedule
    # can publish what Cloudflare blocks from cloud egress. Runs last, and a
    # failure never changes the scrape exit code - local scrape stays the
    # pure backup it was designed to be (see tools/cache_pdf_local.py).
    proc = subprocess.run([sys.executable, 'tools/cache_pdf_local.py'], check=False)
    if proc.returncode:
        print(
            f'cache fill exit={proc.returncode}; scrape result unaffected.',
            file=sys.stderr,
        )


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'Local scrape failed; see logs/data-backups for recovery: {exc}', file=sys.stderr)
        raise SystemExit(1)
