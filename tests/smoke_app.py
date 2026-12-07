"""Opt-in smoke test of the real Flask app and compiled Vite frontend.

Run from the API repository:
    python -m unittest discover -s tests -p smoke_app.py -v
"""

import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class ApplicationSmokeTest(unittest.TestCase):
    def test_application_serves_compiled_frontend(self):
        with tempfile.TemporaryDirectory() as logs, patch.dict(
            os.environ, {"APP_LOG_DIR": logs}
        ):
            try:
                # Import after setting the writable log directory.
                from app import app
                from config import config

                build_dir = Path(config["frontend_dir"])
                index = build_dir / "index.html"
                self.assertTrue(index.is_file(), f"Build not found: {index}")

                assets = sorted((build_dir / "assets").glob("*.js"))
                self.assertTrue(assets, "No compiled Vite JavaScript assets found")
                asset = assets[0]
                asset_url = "/" + asset.relative_to(build_dir).as_posix()

                app.config["TESTING"] = True
                with app.test_client() as client:
                    with client.get("/") as response:
                        print("Frontend entry:", response.status_code)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.data, index.read_bytes())

                    with client.get(asset_url) as response:
                        print("Vite asset:", asset_url, response.status_code)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.data, asset.read_bytes())

                    with client.get("/assets/nonexistent.js") as response:
                        print("Missing asset:", response.status_code)
                        self.assertEqual(response.status_code, 404)

                print("\nRegistered routes:")
                print(app.url_map)
            finally:
                # Close the application's log file before removing its directory.
                logging.shutdown()


if __name__ == "__main__":
    unittest.main()
