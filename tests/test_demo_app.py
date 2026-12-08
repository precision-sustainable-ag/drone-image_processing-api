"""Contract and route tests for the restricted demonstration entry point."""
import copy
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch, MagicMock
from urllib.parse import parse_qs, urlsplit

from demo_app import create_app, resolve_product, SOURCE

ORG = "b31408b9-b0d9-4437-962e-10a1bdd30688"
FLIGHT = "3b2ed4b1-18ba-46fd-9d14-3fb0d09622ed"
HASH = "a" * 64
PATH = f"publication/orthophoto/v1/{HASH}/odm_orthophoto_cog.tif"
BASE = f"/tiler/flights/{FLIGHT}/orthophoto"


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.file = self.root / "site-id" / ORG / "flights" / FLIGHT / PATH
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"test")
        now = datetime.now(timezone.utc)
        self.row = {
            "organization_id": ORG, "flight_id": FLIGHT,
            "mission_start_time": now, "display_name": "Test flight",
            "artifacts": {"orthophoto": SOURCE},
            "publication": {"products": {"orthophoto": {
                "schema_version": 1, "policy_version": 1, "format": "cog",
                "relative_path": PATH, "sha256": "b" * 64, "size_bytes": 4,
                "source": {"relative_path": SOURCE, "sha256": HASH},
                "validated_at": now, "published_at": now,
            }}},
        }

    def product(self, row):
        return row["publication"]["products"]["orthophoto"]

    def test_resolve(self):
        self.assertEqual(resolve_product(self.row, self.root),
                         {"organization_id": ORG, "flight_id": FLIGHT,
                          "artifact": PATH})

    def test_invalid_descriptor(self):
        for key, value in (("schema_version", 2), ("policy_version", 2),
                           ("relative_path", "../outside.tif"),
                           ("sha256", "invalid"), ("size_bytes", 5),
                           ("published_at", None)):
            with self.subTest(key=key):
                row = copy.deepcopy(self.row)
                self.product(row)[key] = value
                self.assertIsNone(resolve_product(row, self.root))

    def test_symlink_rejected(self):
        other = self.file.with_name("other.tif")
        self.file.rename(other)
        self.file.symlink_to(other)
        self.assertIsNone(resolve_product(self.row, self.root))

    def test_routes(self):
        settings = {"VIEWER_DEMO_ORGANIZATION_ID": ORG,
                    "VIEWER_DEMO_FLIGHT_ID": FLIGHT,
                    "VIEWER_DEMO_SLURM_JOB_ID": "123",
                    "TILER_SERVICE_TOKEN": "c" * 64,
                    "VIEWER_DEMO_PASSWORD": "d" * 32,
                    "TILER_INTERNAL_URL": "http://127.0.0.1:8123"}
        config = {"storage_path": str(self.root), "frontend_dir": str(self.root),
                  "database_details": {"connection_string": "mongodb://localhost",
                      "database": "drone-pilot-atlas-sandbox",
                      "collection": "flight-information"}}
        # Use a distinct trusted frontend directory, not the scientific tree.
        config["frontend_dir"] = str(self.root / "frontend")
        Path(config["frontend_dir"]).mkdir()
        with patch.dict(os.environ, settings), patch("config.config", config), \
                patch("demo_app.MongoClient") as mongo, \
                patch("demo_app.build_opener") as opener:
            col = mongo.return_value.__getitem__.return_value.__getitem__.return_value
            col.find.return_value.limit.return_value = [self.row]
            app = create_app()
            app.testing = True
            self.assertEqual(app.test_client().get("/flight-list").status_code, 401)
            client = app.test_client()
            self.assertIn(b'action="./login"', client.get("/").data)
            self.assertEqual(client.get("/flight-list").status_code, 401)
            self.assertEqual(client.post("/login", data={
                "username": "viewer", "password": "wrong"
            }).status_code, 401)
            login = client.post("/login", data={
                "username": "viewer", "password": "d" * 32
            })
            self.assertEqual(login.status_code, 303)
            self.assertEqual(login.headers["Location"], "./")
            cookie = login.headers["Set-Cookie"]
            self.assertIn("Secure", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Strict", cookie)
            self.assertNotIn("Path=", cookie)
            self.assertNotIn("Domain=", cookie)
            self.assertEqual(app.test_client().get(BASE + "/metadata").status_code, 401)
            response = client.get("/flight-list")
            self.assertEqual(response.status_code, 200)
            details = response.json["flights"][FLIGHT]
            self.assertTrue(details["view_only"])
            self.assertNotIn("cog_path", details)
            query = col.find.call_args.args[0]
            self.assertEqual(query["organization_id"], ORG)
            self.assertEqual(query["flight_id"], FLIGHT)
            self.assertEqual(query["processing.slurm_job_id"], "123")
            self.assertEqual(client.get(BASE + "/metadata?artifact=bad").status_code, 404)
            self.assertEqual(client.get("/tiler/flights/other/orthophoto/metadata").status_code, 404)
            self.assertEqual(client.post("/export-images").status_code, 405)
            self.assertEqual(client.get(BASE + "/tiles/18/999999/0.png").status_code, 400)
            opener.return_value.open.assert_not_called()

            upstream = MagicMock()
            upstream.status = 200
            upstream.headers.get_content_type.return_value = "image/png"
            upstream.read.return_value = b"\x89PNG\r\n\x1a\n"
            opener.return_value.open.return_value.__enter__.return_value = upstream
            response = client.get(BASE + "/tiles/18/73042/103669.png")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b"\x89PNG\r\n\x1a\n")
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.get_header("Authorization"), "Bearer " + "c" * 64)
            self.assertEqual(parse_qs(urlsplit(req.full_url).query)["artifact"], [PATH])
            col.find.return_value.limit.return_value = [self.row, self.row]
            self.assertEqual(client.get("/flight-list").json, {"flights": {}})
            self.assertEqual(client.get(BASE + "/metadata").status_code, 404)


if __name__ == "__main__":
    unittest.main()
