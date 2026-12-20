"""tools/render_pdf_stories.py 單元測試。

2026-12-15 卡死回歸鎖：
- 非 PDF 內容（HTML 中間頁，例如 hkscout-ekr.org wpdmdl）＝ permanent；
- 404 等死連結＝ permanent；連線錯誤＝ transient（照舊重試）；
- 逐項失敗唔可以拖垮成個 run：全部失敗都要 exit 0、manifest 照寫、
  failures 文件照寫、GITHUB_OUTPUT 寫 rendered_count——咁 workflow 先
  可以行到 publish／state save，唔會再重演 12-12 起嘅全面停擺。
  渲染本身（PyMuPDF）以本地產生嘅 PDF 測試。

2026-12-16 UA fallback chain 回歸鎖（run #16：scout.org.hk 對完整
Chrome UA 全部 403，對舊自定 UA／enrich 簡短 UA 就正常）：
- 首個 fetch 一定用已實證嘅舊自定 UA；
- 403／非 PDF 換下一個 UA 重試，全部 UA 試先算失敗；
- 全部 403 → transient（聽日重試），唔係 permanent；
- 404／連線錯誤即刻 raise，唔浪費餘下 UA。

2026-12-16 二次診斷（run 49621734842：UA chain 行咗但 3 個 UA 全 403）：
第 4 層 Playwright 真 Chromium 兜底（以 mock 測試，sandbox 裝唔到
browser）：
- urllib 全滅（403／非 PDF／連線錯誤）→ browser 試一次；
- browser 攞到真 PDF → 成功（連 403 都救返）；
- browser 都失敗／返非 PDF → 用返 urllib 最後一個錯誤分類
  （403＝transient 聽日再試、非 PDF＝permanent 照 park）；
- 死連結（404/410/超大檔）→ 即停，browser 一次都唔試。

2026-12-19 第 4 層 pdf-proxy 過橋回歸（CF 封 runner 所有客戶端；
PDF_PROXY_BASE 指到本地 test server 模擬 /api/pdf-proxy）：
- urllib 3 UA 全滅 → 經 proxy 攞到 PDF（browser 唔使開）；
- proxy 502 → 落下一層 browser；
- proxy 413 → off/n 分片拼接成功，唔使 browser；
- proxy 失敗 + browser 都失敗 → 分類照舊（urllib chain 嘅 403
  transient）—— proxy 永遠唔改分類。

2026-12-19 browser v3（CF Managed Challenge 診斷後）：
- _page_looks_like_challenge：title/body 有 "Just a moment"／
  cf-chl／challenge-platform 標記 → True；正常頁／死亡頁 → False；
  page 讀取炸 → False（唔好因為偵測失敗卡住）。
- v2 嘅 reload-bug（解緊挑戰時 reload = 重置進度）已由 v3 嘅
  「挑戰期間絕不 reload」規則取代（integration由 runner run 驗證）。

2026-12-19 Track2 layer-0（本機預抓 PDF cache）：
- pdf_cache_object_path = sha1(pdf_url) 單一來源（本機上載／CI 讀取
  共用同一 path）；
- 命中（%PDF）→ fetch_pdf 即刻返回，CF 全鏈一次都唔打；
- miss（404）／非 PDF 垃圾物件 → 落返原鏈，行為零改變；
- SUPABASE_URL 唔喺 env → 自動 skip（舊 workflow／本地零影響）。
"""
import hashlib
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

spec = importlib.util.spec_from_file_location(
    "render_pdf_stories", Path(__file__).parent / "tools/render_pdf_stories.py"
)
render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render)

PDF_BYTES = None  # lazily built (needs PyMuPDF)


def _sample_pdf() -> bytes:
    global PDF_BYTES
    if PDF_BYTES is None:
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Scout circular sample")
        PDF_BYTES = doc.tobytes()
        doc.close()
    return PDF_BYTES


class _Handler(BaseHTTPRequestHandler):
    UA_LOG: list = []  # 每個成功到達 do_GET 嘅請求 UA（測試會 clear）
    CACHE_MODE = "404"  # Track2 layer-0 cache 路由：pdf / html / 404

    def _send_pdf(self):
        body = _sample_pdf()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, body: bytes):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        ua = self.headers.get("User-Agent", "")
        # UA_LOG 只數 urllib UA chain嘅直接 fetch —— proxy 層請求唔入。
        if not self.path.startswith("/api/pdf-proxy") and not self.path.startswith(
            "/storage/"
        ):
            _Handler.UA_LOG.append(ua)
        if self.path.startswith("/storage/v1/object/public/"):
            # Track2 layer-0 cache 物件：CACHE_MODE 模擬命中/垃圾/缺失。
            if _Handler.CACHE_MODE == "pdf":
                self._send_pdf()
            elif _Handler.CACHE_MODE == "html":
                self._send_html(b"<html><body>not a pdf</body></html>")
            else:
                self.send_error(404, "Not Found")
        elif self.path == "/ok.pdf":
            self._send_pdf()
        elif self.path == "/interstitial":
            self._send_html(b"<html><body>Download will start shortly...</body></html>")
        elif self.path == "/ua-blocked-old.pdf":
            # 模擬「自定 UA 被封、其他 UA 得」→ 必須 fallback 先攞到。
            if "scout-circulars-pdf-story" in ua:
                self.send_error(403, "Forbidden")
            else:
                self._send_pdf()
        elif self.path == "/html-then-pdf":
            # 第一個 UA 返 HTML 假 200（ekr 模式）→ 非 PDF 觸發 retry。
            if "scout-circulars-pdf-story" in ua:
                self._send_html(b"<html><body>js challenge</body></html>")
            else:
                self._send_pdf()
        elif self.path in ("/ua-all-403.pdf", "/proxy-ok.pdf", "/big-slice.pdf"):
            # 模擬 scout.org.hk：全部 UA 都 403 → transient。
            #（proxy-ok/big-slice 直接 fetch 都 403 → 逼出 proxy 層）
            self.send_error(403, "Forbidden")
        elif self.path == "/html-always":
            # 任何 UA 都返 HTML（ekr 模式）→ urllib 鏈全滅先靠 browser。
            self._send_html(b"<html><body>js challenge</body></html>")
        elif self.path.startswith("/api/pdf-proxy"):
            # 模擬圖書館 pdf-proxy（setUpClass 將 PDF_PROXY_BASE 指到呢度）。
            qs = parse_qs(urlsplit(self.path).query)
            u = (qs.get("u") or [""])[0]
            if ("proxy-ok" in u or "big-slice" in u) and "off" in qs:
                # 分片模式：直接返全份（len < n 即 EOF）
                self._send_pdf()
            elif "proxy-ok" in u or "big-slice" in u:
                # 全檔模式：模擬 4MB 單響上限 → 413，逼出分片拼接
                body = b'{"ok":false,"error":"pdf_too_large","bytes":99999999}'
                self.send_response(413)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                # 其他 URL（ua-all-403 等）→ upstream 失敗 → 落下一層 browser
                body = b'{"ok":false,"error":"upstream_unreachable"}'
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        elif self.path == "/missing":
            self.send_error(404, "Not Found")
        else:
            self.send_error(404, "Not Found")

    def log_message(self, *args):  # silence
        pass


class RenderPdfStoriesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        # 第 4 層 pdf-proxy：指到本地 test server，唔好打生產域名。
        cls._old_proxy_base = os.environ.get("PDF_PROXY_BASE")
        os.environ["PDF_PROXY_BASE"] = cls.base

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        if cls._old_proxy_base is None:
            os.environ.pop("PDF_PROXY_BASE", None)
        else:
            os.environ["PDF_PROXY_BASE"] = cls._old_proxy_base

    # --- fetch classification -------------------------------------------------
    def test_fetch_pdf_success(self):
        data = render.fetch_pdf(f"{self.base}/ok.pdf")
        self.assertTrue(data.startswith(b"%PDF"))

    def test_fetch_html_interstitial_is_permanent(self):
        with self.assertRaises(render.FetchError) as ctx:
            render.fetch_pdf(f"{self.base}/interstitial")
        self.assertTrue(ctx.exception.permanent)
        self.assertIn("not PDF data", str(ctx.exception))

    def test_fetch_http_404_is_permanent(self):
        with self.assertRaises(render.FetchError) as ctx:
            render.fetch_pdf(f"{self.base}/missing")
        self.assertTrue(ctx.exception.permanent)
        self.assertIn("404", str(ctx.exception))

    def test_fetch_connection_refused_is_transient(self):
        with self.assertRaises(render.FetchError) as ctx:
            render.fetch_pdf("http://127.0.0.1:9/never-listens.pdf", timeout=2)
        self.assertFalse(ctx.exception.permanent)

    # --- UA fallback chain（2026-12-16 run #16：scout.org.hk 403 回歸） ---
    def test_fetch_primary_ua_is_the_proven_legacy_one(self):
        _Handler.UA_LOG.clear()
        render.fetch_pdf(f"{self.base}/ok.pdf")
        self.assertEqual(_Handler.UA_LOG, ["scout-circulars-pdf-story/1.0"])

    def test_fetch_falls_back_to_next_ua_on_403(self):
        _Handler.UA_LOG.clear()
        data = render.fetch_pdf(f"{self.base}/ua-blocked-old.pdf")
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertEqual(len(_Handler.UA_LOG), 2)  # 舊 UA 403 → 簡短 UA 成功

    def test_fetch_retries_non_pdf_response_with_next_ua(self):
        _Handler.UA_LOG.clear()
        data = render.fetch_pdf(f"{self.base}/html-then-pdf")
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertEqual(len(_Handler.UA_LOG), 2)  # 第一個 UA 返 HTML → 換下一個

    def test_fetch_all_ua_blocked_is_transient_after_full_chain(self):
        _Handler.UA_LOG.clear()
        with self.assertRaises(render.FetchError) as ctx:
            render.fetch_pdf(f"{self.base}/ua-all-403.pdf", timeout=5)
        self.assertFalse(ctx.exception.permanent)  # 403 = 聽日重試，唔係 park
        self.assertIn("403", str(ctx.exception))
        self.assertEqual(len(_Handler.UA_LOG), len(render.FETCH_HEADER_SETS))  # 3 個 UA 全試過

    def test_fetch_http_404_stops_chain_immediately(self):
        _Handler.UA_LOG.clear()
        with self.assertRaises(render.FetchError) as ctx:
            render.fetch_pdf(f"{self.base}/missing")
        self.assertTrue(ctx.exception.permanent)
        self.assertFalse(ctx.exception.ua_retryable)
        self.assertEqual(len(_Handler.UA_LOG), 1)  # 死連結唔浪費餘下 UA

    # --- 第 4 層 browser fallback（12-16 二次診斷：3 UA 全 403） ---
    def test_browser_fallback_rescues_all_ua_403(self):
        _Handler.UA_LOG.clear()
        with mock.patch.object(
            render, "_fetch_via_browser", return_value=_sample_pdf()
        ) as browser:
            data = render.fetch_pdf(f"{self.base}/ua-all-403.pdf", timeout=5)
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertEqual(len(_Handler.UA_LOG), 3)  # urllib 3 個 UA 都試過先去 browser
        browser.assert_called_once()
        self.assertTrue(browser.call_args[0][0].endswith("/ua-all-403.pdf"))

    def test_browser_fallback_failure_keeps_transient_403(self):
        _Handler.UA_LOG.clear()
        with mock.patch.object(
            render, "_fetch_via_browser", side_effect=RuntimeError("launch failed")
        ) as browser:
            with self.assertRaises(render.FetchError) as ctx:
                render.fetch_pdf(f"{self.base}/ua-all-403.pdf", timeout=5)
        self.assertFalse(ctx.exception.permanent)  # 瀏覽器都失敗 → 聽日重試
        self.assertIn("403", str(ctx.exception))
        browser.assert_called_once()

    def test_browser_fallback_rescues_non_pdf_chain(self):
        # 全部 UA 返 HTML（ekr 模式）；真瀏覽器攞到真 PDF → 照出。
        _Handler.UA_LOG.clear()
        with mock.patch.object(render, "_fetch_via_browser", return_value=_sample_pdf()):
            data = render.fetch_pdf(f"{self.base}/html-always", timeout=5)
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertEqual(len(_Handler.UA_LOG), 3)

    def test_browser_non_pdf_keeps_permanent_classification(self):
        # 瀏覽器都只攞到 HTML → 用返 urllib 分類（非 PDF = permanent 照 park）。
        with mock.patch.object(
            render, "_fetch_via_browser", return_value=b"<html>wall</html>"
        ):
            with self.assertRaises(render.FetchError) as ctx:
                render.fetch_pdf(f"{self.base}/html-always", timeout=5)
        self.assertTrue(ctx.exception.permanent)

    def test_browser_not_called_for_dead_link(self):
        with mock.patch.object(render, "_fetch_via_browser") as browser:
            with self.assertRaises(render.FetchError):
                render.fetch_pdf(f"{self.base}/missing")
        browser.assert_not_called()

    def test_browser_fallback_on_connection_error(self):
        # 連線層錯誤都值得試真瀏覽器（TLS 指紋／協商唔同）。
        with mock.patch.object(render, "_fetch_via_browser", return_value=_sample_pdf()):
            data = render.fetch_pdf("http://127.0.0.1:9/nope.pdf", timeout=2)
        self.assertTrue(data.startswith(b"%PDF"))

    # --- 第 4 層 pdf-proxy 過橋（12-19：CF 封 runner 所有客戶端） ---
    def test_proxy_layer_rescues_after_urllib_403(self):
        _Handler.UA_LOG.clear()
        with mock.patch.object(render, "_fetch_via_browser") as browser:
            data = render.fetch_pdf(f"{self.base}/proxy-ok.pdf", timeout=5)
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertEqual(len(_Handler.UA_LOG), 3)  # urllib 3 UA 先試過
        browser.assert_not_called()  # proxy 成功 → 唔使開瀏覽器

    def test_proxy_failure_falls_through_to_browser(self):
        with mock.patch.object(
            render, "_fetch_via_browser", return_value=_sample_pdf()
        ) as browser:
            data = render.fetch_pdf(f"{self.base}/ua-all-403.pdf", timeout=5)
        self.assertTrue(data.startswith(b"%PDF"))
        browser.assert_called_once()

    def test_proxy_413_uses_slice_fallback(self):
        with mock.patch.object(render, "_fetch_via_browser") as browser:
            data = render.fetch_pdf(f"{self.base}/big-slice.pdf", timeout=5)
        self.assertTrue(data.startswith(b"%PDF"))
        browser.assert_not_called()

    def test_proxy_failure_keeps_chain_classification(self):
        # proxy 502 + browser 都失敗 → 分類照舊 = urllib chain 嘅 403 transient。
        with mock.patch.object(
            render, "_fetch_via_browser", side_effect=RuntimeError("launch failed")
        ):
            with self.assertRaises(render.FetchError) as ctx:
                render.fetch_pdf(f"{self.base}/ua-all-403.pdf", timeout=5)
        self.assertFalse(ctx.exception.permanent)
        self.assertIn("403", str(ctx.exception))

    # --- browser v3 challenge detector（12-19） ---
    def test_challenge_page_detector(self):
        class _FakePage:
            def __init__(self, title, content):
                self._t, self._c = title, content

            def title(self):
                return self._t

            def content(self):
                return self._c

        # CF Managed Challenge：title 或 body 有標記
        self.assertTrue(
            render._page_looks_like_challenge(_FakePage("Just a moment...", "<html>"))
        )
        self.assertTrue(
            render._page_looks_like_challenge(
                _FakePage("香港童軍總會", '<script src="/cdn-cgi/challenge-platform/x"></script>')
            )
        )
        # 正常頁 → False
        self.assertFalse(
            render._page_looks_like_challenge(
                _FakePage("香港童軍總會", "<html><body>通告內容</body></html>")
            )
        )
        # page 讀取炸 → False（偵測失敗唔好卡住）
        class _Boom:
            def title(self):
                raise RuntimeError("gone")

            def content(self):
                raise RuntimeError("gone")

        self.assertFalse(render._page_looks_like_challenge(_Boom()))

    # --- Track2 layer-0：Supabase storage PDF cache（12-19） ---
    def test_cache_object_path_is_sha1_keyed(self):
        url = "https://www.scout.org.hk/uploads/tc/x.pdf"
        expected = "pdf-cache/" + hashlib.sha1(url.encode("utf-8")).hexdigest() + ".pdf"
        self.assertEqual(render.pdf_cache_object_path(url), expected)
        # 同一 URL 恆定、唔同 URL 唔同 key
        self.assertEqual(render.pdf_cache_object_path(url), render.pdf_cache_object_path(url))
        self.assertNotEqual(
            render.pdf_cache_object_path(url),
            render.pdf_cache_object_path(url + "?v=2"),
        )

    def test_cache_hit_short_circuits_cf_chain(self):
        _Handler.CACHE_MODE = "pdf"
        try:
            with mock.patch.dict(os.environ, {"SUPABASE_URL": self.base}, clear=False):
                with mock.patch.object(
                    render,
                    "_fetch_once",
                    side_effect=AssertionError("cache hit must skip CF chain"),
                ):
                    data = render.fetch_pdf(f"{self.base}/source-never-called.pdf")
            self.assertTrue(data.startswith(b"%PDF"))
        finally:
            _Handler.CACHE_MODE = "404"

    def test_cache_miss_falls_through_to_chain(self):
        _Handler.CACHE_MODE = "404"
        with mock.patch.dict(os.environ, {"SUPABASE_URL": self.base}, clear=False):
            data = render.fetch_pdf(f"{self.base}/ok.pdf")  # cache 404 → 原鏈攞到
        self.assertTrue(data.startswith(b"%PDF"))

    def test_cache_non_pdf_object_is_ignored(self):
        _Handler.CACHE_MODE = "html"
        try:
            with mock.patch.dict(os.environ, {"SUPABASE_URL": self.base}, clear=False):
                data = render.fetch_pdf(f"{self.base}/ok.pdf")  # 垃圾物件 → 落原鏈
            self.assertTrue(data.startswith(b"%PDF"))
        finally:
            _Handler.CACHE_MODE = "404"

    def test_cache_disabled_without_supabase_env(self):
        with mock.patch.dict(os.environ, {"SUPABASE_URL": ""}, clear=False):
            self.assertIsNone(render._fetch_from_cache("https://x.example/y.pdf"))

    # --- rendering ------------------------------------------------------------
    def test_render_first_page_is_story_jpeg(self):
        from PIL import Image
        jpeg = render.render_first_page_jpeg(_sample_pdf())
        self.assertTrue(jpeg.startswith(b"\xff\xd8\xff"))
        with Image.open(__import__("io").BytesIO(jpeg)) as img:
            self.assertEqual(img.size, (render.W, render.H))

    # --- main(): never deadlock ----------------------------------------------
    def _queue(self, tmp: Path, items) -> Path:
        queue = {"version": 1, "today": "2026-12-15", "generated_at": "test",
                 "count": len(items), "items": items}
        path = tmp / "queue.json"
        path.write_text(json.dumps(queue, ensure_ascii=False), encoding="utf-8")
        return path

    @staticmethod
    def _item(title: str, pdf_url: str) -> dict:
        return {"title": title, "source_site": "總會", "pdf_url": pdf_url,
                "url": pdf_url, "key": f"總會\x1f{pdf_url}"}

    def test_main_partial_failure_still_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            queue_path = self._queue(tmp, [
                self._item("Good", f"{self.base}/ok.pdf"),
                self._item("Bad", f"{self.base}/interstitial"),
            ])
            out = tmp / "out"
            failures_out = tmp / "failures.json"
            github_output = tmp / "github_output"
            old = os.environ.get("GITHUB_OUTPUT")
            os.environ["GITHUB_OUTPUT"] = str(github_output)
            try:
                code = render.main(["--queue", str(queue_path), "--out", str(out),
                                    "--failures-out", str(failures_out)])
            finally:
                if old is None:
                    os.environ.pop("GITHUB_OUTPUT", None)
                else:
                    os.environ["GITHUB_OUTPUT"] = old

            self.assertEqual(code, 0)
            manifest = json.loads((out / "2026-12-15" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["count"], 1)
            self.assertEqual(manifest["items"][0]["title"], "Good")
            failures = json.loads(failures_out.read_text(encoding="utf-8"))
            self.assertEqual(len(failures), 1)
            self.assertTrue(failures[0]["permanent"])
            self.assertIn("rendered_count=1", github_output.read_text(encoding="utf-8"))

    def test_main_all_failures_still_exits_zero(self):
        # 卡死回歸：全數失敗都唔可以 exit 1——否則 publish／state save
        # 全部 skip，checkpoint 永遠唔推進，同一條 item 日日重複。
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            queue_path = self._queue(tmp, [self._item("Dead", f"{self.base}/interstitial")])
            out = tmp / "out"
            failures_out = tmp / "failures.json"
            code = render.main(["--queue", str(queue_path), "--out", str(out),
                                "--failures-out", str(failures_out)])
            self.assertEqual(code, 0)
            manifest = json.loads((out / "2026-12-15" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["count"], 0)
            failures = json.loads(failures_out.read_text(encoding="utf-8"))
            self.assertEqual(len(failures), 1)
            self.assertTrue(failures[0]["permanent"])


if __name__ == "__main__":
    unittest.main()
