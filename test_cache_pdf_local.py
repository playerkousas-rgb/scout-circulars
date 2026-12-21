"""tools/cache_pdf_local.py 單元測試 — Track2 自動補貨擴容（2026-12-19）。

背景：本機 05:00 scrape 後自動跑 cache_pdf_local（local_scrape.py 尾部
掛鉤）。候選唔止 state pending —— 仲要包括 pdf_story_queue 嘅
pending_all（missed + 今日新 notice），先至冇一日 lag。

- collect_candidates：queue ∪ state、pdf_url 去重（queue 行先）、
  failed（parked）兩邊過濾、冇 pdf_url 唔入；
- build_queue_items：真 builder + temp cache/state → 攞到 pending_all；
  cache.json 唔見 → 返 [] 唔炸；
- load_dotenv：KEY=VALUE 解析、已存在 env 唔覆蓋。
"""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "cache_pdf_local", Path(__file__).parent / "tools" / "cache_pdf_local.py"
)
cache_local = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cache_local)


def _cache_fixture(today: str, pdf_url: str = "https://x/new.pdf") -> dict:
    return {
        "last_updated": f"{today} 05:10:00 +0800",
        "data": {
            "hk": [
                {
                    "title": "新通告測試",
                    "pdf_url": pdf_url,
                    "captured_date": today,
                    "date": today,
                }
            ]
        },
    }


class CollectCandidatesTests(unittest.TestCase):
    def test_union_dedup_failed_filtered(self):
        state = {
            "pending": [
                {
                    "key": "A\x1fhttps://x/a.pdf",
                    "pdf_url": "https://x/a.pdf",
                    "title": "state-a",
                },
                {"key": "B\x1fhttps://x/b.pdf", "pdf_url": "https://x/b.pdf"},
            ],
            "failed": ["C\x1fhttps://x/c.pdf"],
        }
        queue_items = [
            {
                "key": "A\x1fhttps://x/a.pdf",
                "pdf_url": "https://x/a.pdf",
                "title": "queue-a",
            },
            {"key": "C\x1fhttps://x/c.pdf", "pdf_url": "https://x/c.pdf"},
            {"key": "D\x1f", "pdf_url": ""},
            {"key": "E\x1fhttps://x/e.pdf", "pdf_url": "https://x/e.pdf"},
        ]
        got = cache_local.collect_candidates(state, queue_items)
        self.assertEqual(
            {i["pdf_url"] for i in got},
            {"https://x/a.pdf", "https://x/b.pdf", "https://x/e.pdf"},
        )
        # queue 一邊行先（佢係「將會被嘗試」嘅權威名單）
        a = next(i for i in got if i["pdf_url"] == "https://x/a.pdf")
        self.assertEqual(a["title"], "queue-a")

    def test_state_pending_survives_empty_queue(self):
        state = {
            "pending": [{"key": "k", "pdf_url": "https://x/p.pdf"}],
            "failed": [],
        }
        got = cache_local.collect_candidates(state, [])
        self.assertEqual([i["pdf_url"] for i in got], ["https://x/p.pdf"])

    def test_queue_items_none_is_safe(self):
        self.assertEqual(cache_local.collect_candidates({"pending": []}, None), [])


class BuildQueueItemsTests(unittest.TestCase):
    def test_returns_pending_all_from_cache_and_state(self):
        import pdf_story_queue

        today = pdf_story_queue.today_hkt()
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            cache_path.write_text(json.dumps(_cache_fixture(today)), encoding="utf-8")
            state_path = Path(tmp) / "state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "pending": [
                            {
                                "key": "P\x1fhttps://x/old.pdf",
                                "pdf_url": "https://x/old.pdf",
                                "title": "舊卡住",
                            }
                        ],
                        "published": [],
                        "failed": [],
                        "last_scanned_date": today,
                    }
                ),
                encoding="utf-8",
            )
            items = cache_local.build_queue_items(state_path, cache_path)
        urls = {i.get("pdf_url") for i in items}
        self.assertIn("https://x/new.pdf", urls)  # 今日新 notice
        self.assertIn("https://x/old.pdf", urls)  # 舊 pending

    def test_missing_cache_returns_empty_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            state_path.write_text(
                json.dumps({"pending": [], "published": [], "failed": []}),
                encoding="utf-8",
            )
            items = cache_local.build_queue_items(
                state_path, Path(tmp) / "nope.json"
            )
        self.assertEqual(items, [])


class _CacheHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/ok.pdf":
            body = b"%PDF-1.4 fake-for-test"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404, "Not Found")

    def log_message(self, *args):  # 靜音 test server
        pass


class FetchLocalLayerTests(unittest.TestCase):
    """四層霰彈 orchestration（12-21：CF 對非瀏覽器客戶端全403）。"""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _CacheHandler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_curl_layer_real_subprocess(self):
        # Linux CI 有 curl、Windows 有 curl.exe — 真 subprocess 打本地 server。
        data = cache_local._fetch_curl(f"{self.base}/ok.pdf")
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(b"%PDF"))

    def test_curl_layer_404_is_none(self):
        self.assertIsNone(cache_local._fetch_curl(f"{self.base}/missing"))

    def test_layers_fallback_until_pdf(self):
        # curl None → requests None → urllib PDF → playwright 唔使開
        with mock.patch.object(cache_local, "_fetch_curl", return_value=None), \
                mock.patch.object(cache_local, "_fetch_requests", return_value=None), \
                mock.patch.object(cache_local, "_fetch_urllib", return_value=b"%PDF-1.4 x"), \
                mock.patch.object(cache_local, "_fetch_browser") as browser:
            data = cache_local.fetch_local("https://x.example/y.pdf")
        self.assertTrue(data.startswith(b"%PDF"))
        browser.assert_not_called()

    def test_non_pdf_layer_output_is_skipped(self):
        # 挑戰頁 HTML 唔當貨 — 落下一層
        with mock.patch.object(cache_local, "_fetch_curl", return_value=b"<html>"), \
                mock.patch.object(cache_local, "_fetch_requests", return_value=b"%PDF-1.4 ok"), \
                mock.patch.object(cache_local, "_fetch_browser") as browser:
            data = cache_local.fetch_local("https://x.example/y.pdf")
        self.assertEqual(data, b"%PDF-1.4 ok")
        browser.assert_not_called()

    def test_all_layers_fail_returns_none(self):
        with mock.patch.object(cache_local, "_fetch_curl", return_value=None), \
                mock.patch.object(cache_local, "_fetch_requests", return_value=None), \
                mock.patch.object(cache_local, "_fetch_urllib", return_value=None), \
                mock.patch.object(cache_local, "_fetch_browser", return_value=None):
            self.assertIsNone(cache_local.fetch_local("https://x.example/y.pdf"))

    def test_layer_exception_does_not_abort(self):
        # 任一層炸（例如佢內部出錯）→ 記低、繼續下一層，唔好成個 run 死
        with mock.patch.object(
            cache_local, "_fetch_curl", side_effect=RuntimeError("boom")
        ), mock.patch.object(
            cache_local, "_fetch_requests", return_value=b"%PDF-1.4 ok"
        ), mock.patch.object(cache_local, "_fetch_browser") as browser:
            data = cache_local.fetch_local("https://x.example/y.pdf")
        self.assertEqual(data, b"%PDF-1.4 ok")
        browser.assert_not_called()


class LoadDotenvTests(unittest.TestCase):
    def test_parses_and_does_not_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                '# comment\nFOO_TEST_A="bar"\nFOO_TEST_B=baz\n', encoding="utf-8"
            )
            with mock.patch.dict(os.environ, {"FOO_TEST_B": "existing"}, clear=False):
                cache_local.load_dotenv(env_file)
                self.assertEqual(os.environ.get("FOO_TEST_A"), "bar")
                # 已存在嘅 env 優先，唔覆蓋
                self.assertEqual(os.environ.get("FOO_TEST_B"), "existing")
            os.environ.pop("FOO_TEST_A", None)


if __name__ == "__main__":
    unittest.main()
