import unittest

import pdf_story_queue as queue


def notice(title: str, captured_date: str) -> dict:
    return {
        "title": title,
        "source_site": "總會",
        "region": "總會",
        "date": captured_date,
        "captured_date": captured_date,
        "url": f"https://example.com/{title}.pdf",
        "pdf_url": f"https://example.com/{title}.pdf",
    }


class PdfStoryCatchupQueueTests(unittest.TestCase):
    def cache(self, *items):
        return {"last_updated": "test", "data": {"總會": list(items)}}

    def test_first_run_after_upgrade_does_not_backfill_before_today(self):
        data = self.cache(
            notice("Nov 30", "2026-11-30"),
            notice("Dec 1", "2026-12-01"),
            notice("Dec 2", "2026-12-02"),
            notice("Older", "2026-11-29"),
        )
        result = queue.build_queue(data, {}, "2026-12-02")

        self.assertEqual(result["scan_start_date"], "2026-12-02")
        self.assertEqual([it["title"] for it in result["items"]], ["Dec 2"])
        self.assertEqual(result["scanned_through"], "2026-12-02")

    def test_checkpoint_scans_every_unseen_date_and_always_checks_today(self):
        data = self.cache(
            notice("Already scanned", "2026-12-01"),
            notice("Missed day", "2026-12-02"),
            notice("Today", "2026-12-03"),
        )
        result = queue.build_queue(data, {"last_scanned_date": "2026-12-01"}, "2026-12-03")

        self.assertEqual(result["scan_start_date"], "2026-12-02")
        self.assertEqual([it["title"] for it in result["items"]], ["Missed day", "Today"])

    def test_published_notice_is_not_requeued_during_catchup(self):
        old = notice("Already posted", "2026-12-01")
        key = queue.notice_key("總會", old["pdf_url"])
        data = self.cache(old, notice("Not posted", "2026-12-02"))
        result = queue.build_queue(data, {"published": [key], "last_scanned_date": "2026-11-30"}, "2026-12-02")

        self.assertEqual([it["title"] for it in result["items"]], ["Not posted"])

    def test_catchup_is_stored_in_pending_beyond_daily_cap(self):
        items = [notice(f"N{i:02}", "2026-12-01") for i in range(22)]
        result = queue.build_queue(
            self.cache(*items), {"last_scanned_date": "2026-11-30"}, "2026-12-02"
        )

        self.assertEqual(result["count"], queue.MAX_DAILY_STORIES)
        self.assertEqual(result["pending_count"], 22)
        self.assertEqual(len(result["pending_all"]), 22)


if __name__ == "__main__":
    unittest.main()
