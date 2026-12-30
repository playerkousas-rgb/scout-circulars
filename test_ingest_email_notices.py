"""2026-12-30：總會「通告提示服務」電郵 → cache.json / enrich.json（CI 抽唔到總會列表期間嘅補入路徑）。

`tools/hq_email_alert.gs` 抄 Gmail → Google Sheet，CI 讀 CSV 匯出交俾
`tools/ingest_email_notices.py`。呢組測試鎖定：
  * 電郵有標題＋直連網址就抄得入（www 有無都當同一份，唔重複入庫）；
  * 一律帶 backfilled_at ＋ suppress_notifications（唔發通知、唔上 Story）；
  * enrich entry 標明 method=hq-email-alert，唔會被 enrich.py 當「未抽出」重抽；
  * 冪等：第二次跑零改動。
"""
import unittest

from tools.ingest_email_notices import (
    REVIEW_LABEL,
    SOURCE,
    csv_url,
    ingest,
    normalize_title,
    normalize_url,
    parse_date,
    parse_rows,
)

HEADER = "received_at,emailed_at,subject,section,title,pdf_url,message_id,ingested_at"
URL_27040 = (
    "https://www.scout.org.hk/uploads/tc/circulars/27040/"
    "%E8%B3%BD%E9%A6%AC%E6%9C%83%E9%9D%92%E5%B9%B4%E9%A0%98%E8%A2%96%E7%8D%8E"
    "%E7%AB%A0%E8%A8%88%E5%8A%83%E7%AC%AC%E4%BA%8C%E6%9C%9F%EF%BC%9A%E5%95%9F"
    "%E5%8B%95%E7%A6%AE%E6%9A%A8%E5%90%8C%E6%A8%82%E6%97%A5.pdf"
)
URL_27048 = (
    "https://www.scout.org.hk/uploads/tc/circulars/27048/"
    "%E3%80%8C%E6%80%A7%E7%BD%AA%E8%A1%8C%E5%AE%9A%E7%BD%AA%E7%B4%80%E9%8C%84"
    "%E6%9F%A5%E6%A0%B8%E3%80%8D%E5%B8%B8%E8%A6%8B%E5%95%8F%E9%A1%8C.pdf"
)
CANON_27040 = normalize_url(URL_27040)

SAMPLE_CSV = "\n".join([
    HEADER,
    f"2026-12-18,2026-12-18 09:02,Circular Services,傳訊及公共事務署通告,"
    f"賽馬會青年領袖獎章計劃第二期：啟動禮暨同樂日,{URL_27040},m-1,2026-12-18 09:05",
    f"2026-12-15,2026-12-15 17:40,Circular Services,政策通告,"
    f"「性罪行定罪紀錄查核」常見問題,{URL_27048},m-2,2026-12-15 17:45",
    "2026-12-16,2026-12-16 10:00,Circular Services,傳訊及公共事務署通告,"
    "總會網頁重組公告,https://scout.org.hk/tc/whats-new/,m-3,2026-12-16 10:05",
    "",
])

OLD_URL = "https://scout.org.hk/uploads/tc/circulars/26963/Cir25_2026.pdf"
NOW = "2026-12-30 09:00:00"


def _cache():
    return {
        "data": {
            SOURCE: [{
                "title": "舊通告", "pdf_url": OLD_URL, "source_site": SOURCE,
                "date": "2026-12-12", "captured_date": "2026-12-12",
            }],
        },
        "notices": [{
            "title": "舊通告", "pdf_url": OLD_URL, "source_site": SOURCE,
            "captured_date": "2026-12-12",
        }],
        "meta": {"total_notices": 1},
        "last_updated": "2026-12-30 06:12:40",
    }


class IngestEmailNoticesTests(unittest.TestCase):
    def test_parses_script_header_and_skips_non_circular_links(self):
        rows = parse_rows(SAMPLE_CSV)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["title"], "賽馬會青年領袖獎章計劃第二期：啟動禮暨同樂日")
        self.assertEqual(rows[0]["section"], "傳訊及公共事務署通告")
        self.assertEqual(rows[0]["message_id"], "m-1")
        self.assertEqual(rows[2]["pdf_url"], "https://scout.org.hk/tc/whats-new/")

    def test_normalizes_url_host_and_title_nfkc(self):
        self.assertEqual(CANON_27040, URL_27040.replace("https://www.", "https://"))
        self.assertEqual(normalize_url("http://www.scout.org.hk/uploads/tc/circulars/27033/P16-26_Poster.pdf#x"),
                         "https://scout.org.hk/uploads/tc/circulars/27033/P16-26_Poster.pdf")
        self.assertEqual(normalize_title(" 賽馬會青年領袖獎章計劃第二期：啟動禮暨同樂日 "),
                         "賽馬會青年領袖獎章計劃第二期:啟動禮暨同樂日")
        self.assertEqual(normalize_title("總監俱樂部12月會訊.pdf"), "總監俱樂部12月會訊")

    def test_parses_dates_and_csv_url(self):
        self.assertEqual(parse_date("2026-12-18 09:02", "2026-12-30"), "2026-12-18")
        self.assertEqual(parse_date("2026-12-18T09:02:00Z", "2026-12-30"), "2026-12-18")
        self.assertEqual(parse_date("", "2026-12-30"), "2026-12-30")
        self.assertEqual(
            csv_url("https://docs.google.com/spreadsheets/d/abc123/edit#gid=42"),
            "https://docs.google.com/spreadsheets/d/abc123/export?format=csv&gid=42",
        )
        self.assertEqual(csv_url("https://example.com/list.csv"), "https://example.com/list.csv")

    def test_ingests_rows_with_backfill_flags_and_no_notifications(self):
        cache, enrich = _cache(), {}
        summary = ingest(cache, enrich, parse_rows(SAMPLE_CSV), today="2026-12-30", now=NOW)
        self.assertEqual(summary, {"ingested": 2, "skipped_existing": 0, "skipped_invalid": 1})
        self.assertEqual(len(cache["data"][SOURCE]), 3)
        self.assertEqual(len(cache["notices"]), 3)
        self.assertEqual(cache["meta"]["total_notices"], 3)
        self.assertEqual(cache["last_updated"][:10], "2026-12-30")

        row = next(r for r in cache["data"][SOURCE] if r["pdf_url"] == CANON_27040)
        notice = next(r for r in cache["notices"] if r["pdf_url"] == CANON_27040)
        self.assertEqual(row["title"], "賽馬會青年領袖獎章計劃第二期:啟動禮暨同樂日")
        self.assertEqual(row["date"], "2026-12-18")  # 電郵收到日，唔係今日
        self.assertEqual(row["captured_date"], "2026-12-18")
        self.assertEqual(row["published_date"], "2026-12-18")
        self.assertEqual(row["backfilled_at"], "2026-12-30")
        self.assertIs(row["suppress_notifications"], True)
        self.assertEqual(notice["captured_date"], "2026-12-18")
        self.assertIs(notice["suppress_notifications"], True)

        entry = enrich[CANON_27040]
        self.assertEqual(entry["source"], SOURCE)
        self.assertEqual(entry["method"], "hq-email-alert")
        self.assertEqual(entry["error"], "")
        self.assertEqual(entry["title_check"], "verified")
        self.assertEqual(entry["notice_correction"], REVIEW_LABEL)
        self.assertEqual(entry["deadline"], "")
        self.assertEqual(entry["audience"], "")
        self.assertEqual(entry["email_section"], "傳訊及公共事務署通告")
        self.assertTrue(entry["categories"])
        self.assertEqual(entry["subscription_catalog_version"], "3.3.0")
        self.assertIn("電郵", entry["date_evidence"])

    def test_idempotent_second_run(self):
        cache, enrich = _cache(), {}
        ingest(cache, enrich, parse_rows(SAMPLE_CSV), today="2026-12-30", now=NOW)
        before = len(cache["data"][SOURCE])
        enriched_at = enrich[CANON_27040]["enriched_at"]
        summary = ingest(cache, enrich, parse_rows(SAMPLE_CSV), today="2026-12-31", now="2026-12-31 09:00:00")
        self.assertEqual(summary["ingested"], 0)
        self.assertEqual(summary["skipped_existing"], 2)
        self.assertEqual(len(cache["data"][SOURCE]), before)
        # 舊記錄唔會被第二日嘅 run 蓋走（reviewed_at 留返第一次入庫日）
        self.assertEqual(enrich[CANON_27040]["reviewed_at"], "2026-12-30")
        self.assertEqual(enrich[CANON_27040]["enriched_at"], enriched_at)

    def test_skips_notice_already_in_cache_under_www_form(self):
        cache = _cache()
        cache["data"][SOURCE].append({
            "title": "賽馬會青年領袖獎章計劃第二期:啟動禮暨同樂日",
            "pdf_url": URL_27040,  # 舊記錄寫 www 版本
            "source_site": SOURCE, "date": "2026-12-18", "captured_date": "2026-12-18",
        })
        cache["notices"].append({
            "title": "賽馬會青年領袖獎章計劃第二期:啟動禮暨同樂日",
            "pdf_url": URL_27040, "source_site": SOURCE, "captured_date": "2026-12-18",
        })
        enrich = {}
        summary = ingest(cache, enrich, parse_rows(SAMPLE_CSV), today="2026-12-30", now=NOW)
        self.assertEqual(summary["ingested"], 1)  # 27048 入，27040 唔重複
        self.assertNotIn(CANON_27040, enrich)

    def test_enriched_entry_counts_as_complete_so_enrich_py_skips_it(self):
        from enrich import has_current_enrichment_tags

        cache, enrich = _cache(), {}
        ingest(cache, enrich, parse_rows(SAMPLE_CSV), today="2026-12-30", now=NOW)
        entry = enrich[CANON_27040]
        self.assertTrue(has_current_enrichment_tags(entry, require_enrich_version=False))
        self.assertTrue(has_current_enrichment_tags(entry, require_enrich_version=True))

    def test_core_merge_keeps_injected_rows_after_remote_refresh(self):
        import core

        cache, enrich = _cache(), {}
        ingest(cache, enrich, parse_rows(SAMPLE_CSV), today="2026-12-30", now=NOW)
        local_records = core.iter_records_from_cache(cache)
        remote_records = [r for r in local_records if r["pdf_url"] == OLD_URL]
        merged = core.merge_reviewed_backfills(remote_records, local_records)
        urls = {r["pdf_url"] for r in merged}
        self.assertIn(CANON_27040, urls)
        self.assertIn(OLD_URL, urls)


if __name__ == "__main__":
    unittest.main()