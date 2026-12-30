import json
import unittest

from tools.apply_notice_corrections import MISSING_HQ_BACKFILLS, apply_corrections


def _title_of(rows, url):
    for row in rows:
        if isinstance(row, dict) and (row.get("pdf_url") or row.get("url")) == url:
            return row.get("title")
    return None


class ApplyNoticeCorrectionsTests(unittest.TestCase):
    def make_enrich(self):
        title_announcement = "童軍訓練班及活動專用特惠菜式"
        title_activity = "新東毅行.越嶺同行"
        return {
            "menu.pdf": {
                "title": title_announcement,
                "source": "總會",
                "categories": [{"id": "training", "label": "訓練"}],
                "subscription_tags": ["category:training", "training:童軍", "course:scout-explorer-badge"],
                "subscription_tag_details": [
                    {"id": "category:training", "label": "訓練", "kind": "category"},
                    {"id": "training:童軍", "label": "所有童軍訓練", "kind": "training"},
                    {"id": "course:scout-explorer-badge", "label": "探險章", "kind": "course"},
                ],
            },
            "hike.pdf": {
                "title": title_activity,
                "source": "總會",
                "categories": [{"id": "announcement", "label": "公布"}],
                "subscription_tags": ["category:announcement", "course:venture-expedition"],
                "subscription_tag_details": [
                    {"id": "category:announcement", "label": "公布", "kind": "category"},
                    {"id": "course:venture-expedition", "label": "遠足", "kind": "course"},
                ],
            },
            "hike-mirror.pdf": {
                "title": title_activity,
                "source": "新界東地域",
                "categories": [{"id": "announcement", "label": "公布"}],
                "subscription_tags": ["category:announcement"],
                "subscription_tag_details": [
                    {"id": "category:announcement", "label": "公布", "kind": "category"},
                ],
            },
            "unrelated.pdf": {
                "title": "一般通告",
                "categories": [{"id": "announcement", "label": "公布"}],
                "subscription_tags": ["category:announcement"],
            },
        }

    def test_corrects_categories_and_preserves_independent_topic_tags(self):
        enrich = self.make_enrich()
        summary = apply_corrections(enrich)
        menu = enrich["menu.pdf"]
        hike = enrich["hike.pdf"]
        self.assertEqual(summary, {"corrected_categories": 3})
        self.assertEqual(menu["categories"][0]["id"], "announcement")
        self.assertIn("category:announcement", menu["subscription_tags"])
        self.assertNotIn("category:training", menu["subscription_tags"])
        self.assertFalse(any(tag.startswith("training:") for tag in menu["subscription_tags"]))
        self.assertFalse(any(detail["id"].startswith("training:") for detail in menu["subscription_tag_details"]))
        self.assertIn("course:scout-explorer-badge", menu["subscription_tags"])
        self.assertEqual(hike["categories"][0]["id"], "activity")
        self.assertIn("activity:other", hike["subscription_tags"])
        self.assertNotIn("category:announcement", hike["subscription_tags"])
        self.assertIn("course:venture-expedition", hike["subscription_tags"])
        self.assertEqual(enrich["hike-mirror.pdf"]["categories"][0]["id"], "activity")
        self.assertEqual(enrich["unrelated.pdf"]["categories"][0]["id"], "announcement")

    def test_rule_is_repeatable(self):
        enrich = self.make_enrich()
        apply_corrections(enrich)
        corrected = {key: value.copy() for key, value in enrich.items()}
        apply_corrections(enrich)
        self.assertEqual(enrich, corrected)


class NoticeCorrections2026_11_04Tests(unittest.TestCase):
    """2026-11-04 用戶確認嘅三張通告：改名、標籤、網頁型通告補分類。"""

    GRANTHAM = "https://scout.org.hk/uploads/tc/circulars/26576/CPA202607_Grantham_Chi_2026.pdf"
    WINTER = "https://scout.org.hk/uploads/tc/circulars/26582/Cir23_2026_冬日弦音-•-聖誕燒烤派對.pdf"
    TKO = "https://hkscout-tko.org/notice/?nid=209"

    def make_snapshot(self):
        listing_title = "葛量洪青少年制服團隊傑出服務奬2026-2027"
        bad_title = "2.1 11至26歲(以本通告發出日為準)的童軍、深資童軍或樂行童軍支部成員;"
        winter_title = "冬日弦音 • 聖誕燒烤派對"
        tko_title = "11-2026 小童軍支部 - 「小草」賀新春—小童軍親子利是封設計比賽 (截止: 2026-12-26)"
        notices = [
            {"title": bad_title, "pdf_url": self.GRANTHAM, "source_site": "總會"},
            {"title": winter_title, "pdf_url": self.WINTER, "source_site": "總會"},
            {"title": tko_title, "pdf_url": self.TKO, "source_site": "將軍澳區"},
        ]
        cache = {
            "data": {"總會": notices[:2], "將軍澳區": notices[2:]},
            "notices": notices,
        }
        enrich = {
            self.GRANTHAM: {
                "title": bad_title, "source": "總會", "audience": "",
                "categories": [{"id": "service", "label": "服務", "score": 3.0, "evidence": ["社會服務"]}],
                "branch_tags": ["童軍", "深資童軍", "樂行童軍"],
                "subscription_tags": ["category:service"],
                "subscription_tag_details": [],
                "title_check": "corrected", "listing_title": listing_title,
            },
            self.WINTER: {
                "title": winter_title, "source": "總會", "audience": "",
                "categories": [{"id": "announcement", "label": "公布", "score": 3.0, "evidence": []}],
                "subscription_tags": ["category:announcement"],
                "subscription_tag_details": [], "branch_tags": [],
            },
        }
        return cache, enrich, listing_title, tko_title

    def test_today_notices_are_corrected_and_idempotent(self):
        cache, enrich, listing_title, tko_title = self.make_snapshot()
        summary = apply_corrections(enrich, cache)
        self.assertEqual(summary["corrected_categories"], 2)
        self.assertEqual(summary["restored_titles"], 1)
        self.assertEqual(summary["injected_entries"], 1)

        grantham = enrich[self.GRANTHAM]
        self.assertEqual(grantham["title"], listing_title)
        self.assertEqual(grantham["title_check"], "verified")
        self.assertEqual([c["id"] for c in grantham["categories"]], ["announcement"])
        self.assertEqual(grantham["audience"], "童軍、深資童軍、樂行童軍")
        self.assertEqual(sorted(grantham["branch_tags"]), ["樂行童軍", "深資童軍", "童軍"])
        self.assertEqual(grantham["subscription_tags"], ["category:announcement"])
        # cache 兩份副本（data + notices）都要還原
        # （2026-12-30：apply_notice_corrections 會注入 8 條總會 backfill 並按日期重排，
        #   所以唔再假設呢兩份副本嘅 [0] 一定係葛量洪——改用 URL 搵。）
        self.assertEqual(_title_of(cache["data"]["總會"], self.GRANTHAM), listing_title)
        self.assertEqual(_title_of(cache["notices"], self.GRANTHAM), listing_title)

        winter = enrich[self.WINTER]
        self.assertEqual([c["id"] for c in winter["categories"]], ["activity"])
        self.assertIn("activity:other", winter["subscription_tags"])

        tko = enrich[self.TKO]
        self.assertEqual(tko["title"], tko_title)
        self.assertEqual([c["id"] for c in tko["categories"]], ["competition"])
        self.assertEqual(tko["branch_tags"], ["小童軍"])
        self.assertEqual(tko["deadline"], "2026-12-26")
        self.assertEqual(tko["method"], "site-listing")

        second = apply_corrections(enrich, cache)
        self.assertNotIn("restored_titles", second)
        self.assertNotIn("injected_entries", second)

    def test_no_cache_means_no_title_or_inventory_changes(self):
        """舊測試（只傳 enrich）唔應該被新功能影響。"""
        cache, enrich, _listing, _tko = self.make_snapshot()
        bad_title = cache["notices"][0]["title"]
        summary = apply_corrections(enrich)
        self.assertEqual(summary, {"corrected_categories": 1})
        self.assertNotIn(self.TKO, enrich)
        # 冇 cache 就唔改名、唔補 entry；兩份資料維持原狀。
        self.assertEqual(enrich[self.GRANTHAM]["title"], bad_title)
        self.assertEqual(cache["notices"][0]["title"], bad_title)


class NoticeCorrections2026_11_05Tests(unittest.TestCase):
    """New title rules must also repair complete entries skipped by incremental enrich."""

    def test_2026_11_06_student_uniform_subsidy_is_announcement(self):
        """今日真實個案：總會「學生隊員制服資助計劃」存檔標籤係訓練（內文「課程」）。

        用戶規則：呢張每年都出、名一樣，一律公布。修正步驟（每日發布前執行）
        要將存檔 categories／subscription_tags 由 training 改返 announcement。
        """
        enrich = {
            "https://scout.org.hk/uploads/tc/circulars/26656/ACR202604C_學生隊員制服資助計劃.pdf": {
                "source": "總會",
                "title": "學生隊員制服資助計劃",
                "audience": "幼童軍、樂行童軍",
                "categories": [{"id": "training", "label": "訓練", "score": 3.0, "evidence": ["課程"]}],
                "subscription_tags": ["category:training", "training:幼童軍", "training:樂行童軍"],
                "subscription_tag_details": [
                    {"id": "category:training", "label": "所有訓練", "kind": "category"},
                    {"id": "training:幼童軍", "label": "所有幼童軍訓練", "kind": "training"},
                ],
            }
        }
        summary = apply_corrections(enrich)
        self.assertEqual(summary.get("corrected_categories"), 1)
        record = next(iter(enrich.values()))
        self.assertEqual([c["id"] for c in record["categories"]], ["announcement"])
        self.assertIn("category:announcement", record["subscription_tags"])
        self.assertFalse(any(tag.startswith("training:") for tag in record["subscription_tags"]))

        # 冪等：再跑一次唔會再加嘢
        again = apply_corrections(enrich)
        self.assertEqual(again.get("corrected_categories"), 1)
        self.assertEqual([c["id"] for c in record["categories"]], ["announcement"])

    def test_named_title_categories_are_reapplied_idempotently(self):
        cases = {
            "rally.pdf": (
                "2026年香港童軍大會操步操比賽、隊列比賽及升旗比賽成績公布",
                "activity", "category:competition",
            ),
            "camp.pdf": (
                "童軍田徑會第35期會員集訓(P116/2026)",
                "announcement", "category:training",
            ),
            "canoe.pdf": (
                "帆布獨木舟建造班",
                "announcement", "category:training",
            ),
            "aviation.pdf": (
                "第 22屆初級航空活動章訓練班暨第6屆童軍風箏章(興趣組)訓練班",
                "announcement", "category:training",
            ),
        }
        enrich = {
            url: {
                "title": title,
                "source": "總會",
                "audience": "童軍" if url == "aviation.pdf" else "",
                "categories": [{"id": old_id, "label": "舊分類"}],
                "branch_tags": [],
                "subscription_tags": [f"category:{old_id}", "course:scout-kite-badge"],
                "subscription_tag_details": [],
                "subscription_catalog_version": "current",
                "enrich_version": "3.9",
            }
            for url, (title, old_id, _want_tag) in cases.items()
        }

        summary = apply_corrections(enrich)
        self.assertEqual(summary, {"corrected_categories": 4})
        for url, (_title, _old_id, want_tag) in cases.items():
            with self.subTest(url=url):
                record = enrich[url]
                self.assertEqual([c["id"] for c in record["categories"]],
                                 [want_tag.removeprefix("category:")])
                self.assertIn(want_tag, record["subscription_tags"])
                self.assertIn("course:scout-kite-badge", record["subscription_tags"])

        corrected = {
            url: (entry["categories"], entry["subscription_tags"], entry["subscription_tag_details"])
            for url, entry in enrich.items()
        }
        apply_corrections(enrich)
        self.assertEqual(
            corrected,
            {url: (entry["categories"], entry["subscription_tags"], entry["subscription_tag_details"])
             for url, entry in enrich.items()},
        )


class NoticeCorrections2026_12_30Tests(unittest.TestCase):
    """2026-12-30：scout.org.hk 防火牆收緊，CI 由 12-12 起抽唔到總會通告；
    官網 12 月列表有、cache 冇嘅 8 條記錄由 agent 線核實後離線補返（唔發通知）。"""

    URLS = [
        "https://scout.org.hk/uploads/tc/circulars/27054/%E7%B8%BD%E7%9B%A3%E4%BF%B1%E6%A8%82%E9%83%A82026%E5%B9%B412%E6%9C%88%E8%99%9F%E6%9C%83%E8%A8%8A.pdf",
        "https://scout.org.hk/uploads/tc/circulars/27040/%E8%B3%BD%E9%A6%AC%E6%9C%83%E9%9D%92%E5%B9%B4%E9%A0%98%E8%A2%96%E7%8D%8E%E7%AB%A0%E8%A8%88%E5%8A%83%E7%AC%AC%E4%BA%8C%E6%9C%9F%EF%BC%9A%E5%95%9F%E5%8B%95%E7%A6%AE%E6%9A%A8%E5%90%8C%E6%A8%82%E6%97%A5.pdf",
        "https://scout.org.hk/uploads/tc/circulars/27048/%E3%80%8C%E6%80%A7%E7%BD%AA%E8%A1%8C%E5%AE%9A%E7%BD%AA%E7%B4%80%E9%8C%84%E6%9F%A5%E6%A0%B8%E3%80%8D%E5%B8%B8%E8%A6%8B%E5%95%8F%E9%A1%8C.pdf",
        "https://scout.org.hk/uploads/tc/circulars/27033/P16-26_Poster.pdf",
        "https://scout.org.hk/uploads/tc/circulars/27032/P16-26.pdf",
        "https://scout.org.hk/uploads/tc/circulars/27041/Bulletin_R36i6_L.pdf",
        "https://scout.org.hk/uploads/tc/circulars/26854/Spec_cir_31-26_form_v.xlsx",
        "https://scout.org.hk/uploads/tc/circulars/26970/Adm34-form.xlsx",
    ]
    OLD = "https://scout.org.hk/uploads/tc/circulars/26963/Cir25_2026.pdf"

    def make_snapshot(self):
        cache = {
            "data": {
                "總會": [{
                    "title": "舊通告", "pdf_url": self.OLD, "source_site": "總會",
                    "date": "2026-12-12", "captured_date": "2026-12-12",
                }],
            },
            "notices": [{
                "title": "舊通告", "pdf_url": self.OLD, "source_site": "總會",
                "captured_date": "2026-12-12",
            }],
            "meta": {"total_notices": 1},
        }
        return cache, {}

    def test_injects_all_eight_with_backfill_flags_and_no_notifications(self):
        self.assertEqual(set(MISSING_HQ_BACKFILLS), set(self.URLS))
        cache, enrich = self.make_snapshot()
        summary = apply_corrections(enrich, cache)
        self.assertEqual(summary["backfilled_missing_hq"], 8)
        self.assertNotIn("injected_entries", summary)
        self.assertEqual(len(cache["data"]["總會"]), 9)
        self.assertEqual(len(cache["notices"]), 9)
        self.assertEqual(cache["meta"]["total_notices"], 9)
        # 日期照官網發出日（唔係今日），兩份副本都要帶 backfilled_at ＋ suppress_notifications
        for url in self.URLS:
            row = next(r for r in cache["data"]["總會"] if r["pdf_url"] == url)
            notice = next(r for r in cache["notices"] if r["pdf_url"] == url)
            self.assertEqual(row["source_site"], "總會")
            self.assertEqual(row["date"], row["captured_date"])
            self.assertEqual(row["published_date"], row["date"])
            self.assertEqual(row["backfilled_at"], "2026-12-30")
            self.assertIs(row["suppress_notifications"], True)
            self.assertEqual(notice["captured_date"], row["date"])
            self.assertIs(notice["suppress_notifications"], True)
            entry = enrich[url]
            self.assertEqual(entry["source"], "總會")
            self.assertEqual(entry["title"], row["title"])
            self.assertEqual(entry["method"], "site-listing")
            self.assertEqual(entry["error"], "")
            self.assertEqual(entry["reviewed_at"], "2026-12-30")
            self.assertTrue(entry["date_evidence"])
            self.assertTrue(entry["categories"])
        # 官網分類明確嘅三張：標題規則估錯都以官網「活動／訓練」為準
        for url in (self.URLS[3], self.URLS[4], self.URLS[6]):
            self.assertEqual([c["id"] for c in enrich[url]["categories"]], ["activity"])
            self.assertIn("activity:other", enrich[url]["subscription_tags"])
        # 其餘四張跟標題規則（公布）；27040 標題規則本身已判活動
        for url in (self.URLS[0], self.URLS[2], self.URLS[5], self.URLS[7]):
            self.assertEqual([c["id"] for c in enrich[url]["categories"]], ["announcement"])
        self.assertEqual([c["id"] for c in enrich[self.URLS[1]]["categories"]], ["activity"])
        # notify.find_new_notices：baseline 空都唔會當新通告發（淨係舊通告會出）
        import notify
        fresh = [n["pdf_url"] for n in notify.find_new_notices(cache, {})]
        self.assertEqual(fresh, [self.OLD])
        self.assertFalse(set(fresh) & set(self.URLS))

    def test_repeatable(self):
        cache, enrich = self.make_snapshot()
        apply_corrections(enrich, cache)
        snapshot = (json.dumps(cache, ensure_ascii=False, sort_keys=True),
                    json.dumps(enrich, ensure_ascii=False, sort_keys=True))
        second = apply_corrections(enrich, cache)
        self.assertNotIn("backfilled_missing_hq", second)
        self.assertEqual(snapshot, (json.dumps(cache, ensure_ascii=False, sort_keys=True),
                                    json.dumps(enrich, ensure_ascii=False, sort_keys=True)))

    def test_existing_url_is_not_overwritten(self):
        cache, enrich = self.make_snapshot()
        cache["data"]["總會"].append({
            "title": "CI 真抽到嘅版本", "pdf_url": self.URLS[0], "source_site": "總會",
            "date": "2026-12-22", "captured_date": "2026-12-22",
        })
        summary = apply_corrections(enrich, cache)
        self.assertEqual(summary["backfilled_missing_hq"], 7)
        self.assertEqual(_title_of(cache["data"]["總會"], self.URLS[0]), "CI 真抽到嘅版本")
        self.assertNotIn(self.URLS[0], enrich)


if __name__ == "__main__":
    unittest.main()
