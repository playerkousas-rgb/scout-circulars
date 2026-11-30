import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "pdf_story_storage", Path(__file__).parent / ".github/scripts/pdf_story_storage.py"
)
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


class PdfStoryStateDownloadTests(unittest.TestCase):
    def _http_error(self, code, body):
        return HTTPError("https://storage.invalid/", code, "error", {}, __import__("io").BytesIO(body))

    def test_explicit_missing_object_http_400_starts_empty_state(self):
        body = json.dumps({"statusCode": "404", "error": "Not Found", "message": "Object not found"}).encode()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_KEY": "test"}), \
                patch.object(storage, "ensure_bucket"), \
                patch.object(storage, "urlopen", side_effect=self._http_error(400, body)):
            output = Path(tmp) / "state.json"
            storage.download_state(output)
            self.assertEqual(json.loads(output.read_text()), {"pending": [], "published": [], "daily_counts": {}})

    def test_unrelated_http_400_surfaces_storage_detail(self):
        body = json.dumps({"message": "Invalid bucket configuration"}).encode()
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_KEY": "test"}), \
                patch.object(storage, "ensure_bucket"), \
                patch.object(storage, "urlopen", side_effect=self._http_error(400, body)):
            with self.assertRaisesRegex(RuntimeError, "Invalid bucket configuration"):
                storage.download_state(Path(tmp) / "state.json")


if __name__ == "__main__":
    unittest.main()
