import tempfile
import unittest
from pathlib import Path

from flask import Flask

from frontend import register_frontend_routes


class FrontendTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.build = self.root / "build"
        (self.build / "assets").mkdir(parents=True)
        (self.build / "index.html").write_text("<html>viewer</html>", encoding="utf-8")
        (self.build / "assets" / "index-123.js").write_text("console.log('viewer')", encoding="utf-8")
        (self.build / "logo.png").write_bytes(b"test image")
        (self.root / "private.txt").write_text("not public", encoding="utf-8")

        app = Flask(__name__, static_folder=None)
        register_frontend_routes(app, str(self.build))

        @app.get("/ping")
        def ping():
            return {"status": "healthy"}

        self.client = app.test_client()

    def test_entry_page(self):
        with self.client.get("/") as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"viewer", response.data)

    def test_vite_asset(self):
        with self.client.get("/assets/index-123.js") as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"console.log", response.data)

    def test_public_asset(self):
        with self.client.get("/logo.png") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b"test image")

    def test_missing_assets_and_unknown_paths_return_404(self):
        for path in ("/assets/missing.js", "/missing.png", "/unknown", "/explore"):
            with self.subTest(path=path), self.client.get(path) as response:
                self.assertEqual(response.status_code, 404)

    def test_traversal_outside_build_is_rejected(self):
        with self.client.get("/%2e%2e/private.txt") as response:
            self.assertEqual(response.status_code, 404)
            self.assertNotIn(b"not public", response.data)

    def test_specific_api_routes_take_precedence(self):
        with self.client.get("/ping") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json, {"status": "healthy"})


if __name__ == "__main__":
    unittest.main()
