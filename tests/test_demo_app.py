"""Contract and route tests for the restricted demonstration entry point."""
import copy
from contextlib import ExitStack
from io import BytesIO
from urllib.error import HTTPError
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
            self.assertEqual(client.post("/export-images").status_code, 400)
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


    def cache_fixture(self, invite_token="", invite_expiry=""):
        settings = {"VIEWER_DEMO_ORGANIZATION_ID": ORG,
                    "VIEWER_DEMO_FLIGHT_ID": FLIGHT,
                    "VIEWER_DEMO_SLURM_JOB_ID": "123",
                    "TILER_SERVICE_TOKEN": "c" * 64,
                    "VIEWER_DEMO_PASSWORD": "d" * 32,
                    "VIEWER_DEMO_INVITE_TOKEN": invite_token,
                    "VIEWER_DEMO_INVITE_EXPIRY": invite_expiry,
                    "TILER_INTERNAL_URL": "http://127.0.0.1:8123"}
        frontend = self.root / "frontend"
        frontend.mkdir()
        config = {"storage_path": str(self.root), "frontend_dir": str(frontend),
                  "database_details": {"connection_string": "mongodb://localhost",
                      "database": "drone-pilot-atlas-sandbox",
                      "collection": "flight-information"}}
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, settings))
        stack.enter_context(patch("config.config", config))
        mongo = stack.enter_context(patch("demo_app.MongoClient"))
        opener = stack.enter_context(patch("demo_app.build_opener"))
        col = mongo.return_value.__getitem__.return_value.__getitem__.return_value
        col.find.return_value.limit.return_value = [self.row]
        app = create_app()
        app.testing = True
        client = app.test_client()
        login = client.post("/login", data={
            "username": "viewer", "password": "d" * 32
        }, base_url="https://localhost")
        self.assertEqual(login.status_code, 303)
        upstream = MagicMock()
        upstream.status = 200
        upstream.headers.get_content_type.return_value = "image/png"
        upstream.read.return_value = b"\x89PNG\r\n\x1a\n"
        request_upstream = opener.return_value.open
        request_upstream.return_value.__enter__.return_value = upstream
        return app, client, col, request_upstream

    def discovery_fixture(self):
        self.row["mission_start_time"] = datetime(2024, 5, 16, 23, 59, 59)
        self.row["flight_bounding_box_3857"] = [
            [10, 10], [20, 10], [20, 20], [10, 20]
        ]
        app, client, col, upstream = self.cache_fixture()
        query = {
            "start_date": "2024-05-01",
            "end_date": "2024-05-16",
            "polygon_coordinates": [[[15, 15], [25, 15], [25, 25],
                                     [15, 25], [15, 15]]],
        }
        return app, client, col, upstream, query

    def test_discovery_matches_inclusive_dates_and_overlap(self):
        app, client, col, upstream, query = self.discovery_fixture()
        response = client.post("/flight-list", json=query,
                               base_url="https://localhost")
        self.assertEqual(response.status_code, 200)
        details = response.json["flights"][FLIGHT]
        self.assertTrue(details["view_only"])
        self.assertNotIn("flight_bounding_box_3857", details)
        self.assertNotIn("cog_path", details)
        lookup = col.find.call_args.args[0]
        self.assertEqual(lookup["organization_id"], ORG)
        self.assertEqual(lookup["flight_id"], FLIGHT)
        self.assertEqual(lookup["processing.slurm_job_id"], "123")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(client.get("/flight-list",
                                    base_url="https://localhost").json,
                         response.json)
        upstream.assert_not_called()

    def test_discovery_excludes_nonmatching_flights(self):
        app, client, col, upstream, query = self.discovery_fixture()
        for changes in (
            {"start_date": "2024-05-17", "end_date": "2024-05-30"},
            {"end_date": "2024-05-15"},
            {"polygon_coordinates": [[[21, 21], [25, 21], [25, 25], [21, 25]]]},
        ):
            with self.subTest(changes=changes):
                response = client.post("/flight-list", json=query | changes,
                                       base_url="https://localhost")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json, {"flights": {}})
        for geometry in (None, [[0, 0], [1, 1]], [[0, 0]] * 4):
            with self.subTest(geometry=geometry):
                self.row["flight_bounding_box_3857"] = geometry
                response = client.post("/flight-list", json=query,
                                       base_url="https://localhost")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json, {"flights": {}})
        upstream.assert_not_called()

    def test_discovery_rejects_malformed_requests(self):
        app, client, col, upstream, query = self.discovery_fixture()
        col.find.reset_mock()
        for changes in (
            {"start_date": "2024-02-30"},
            {"start_date": "2024-05-17"},
            {"end_date": "2024-05-16T00:00:00Z"},
            {"polygon_coordinates": []},
            {"polygon_coordinates": [[[0, 0]] * 4]},
            {"polygon_coordinates": [[[0, 0], [1, 1], [0, 1], [1, 0]]]},
            {"polygon_coordinates": [[[0, 0], [2, 0], [1, 1], [0, 1]]]},
            {"polygon_coordinates": [[[0, 0], [1, 0], [1, True], [0, 1]]]},
            {"polygon_coordinates": [[[0, 0], [1, 0], [1, 1], [0, 2e7 + 1e6]]]},
            {"organization_id": "other"},
        ):
            with self.subTest(changes=changes):
                response = client.post("/flight-list", json=query | changes,
                                       base_url="https://localhost")
                self.assertEqual(response.status_code, 400)
        for body in ("{", "null", " " * 4097):
            response = client.post("/flight-list", data=body,
                                   content_type="application/json",
                                   base_url="https://localhost")
            self.assertEqual(response.status_code, 400)
        col.find.assert_not_called()
        upstream.assert_not_called()

    def test_discovery_requires_authorized_published_flight(self):
        app, client, col, upstream, query = self.discovery_fixture()
        col.find.reset_mock()
        self.assertEqual(app.test_client().post(
            "/flight-list", json=query).status_code, 401)
        col.find.assert_not_called()
        for rows in ([], [self.row, self.row]):
            col.find.return_value.limit.return_value = rows
            response = client.post("/flight-list", json=query,
                                   base_url="https://localhost")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json, {"flights": {}})
        col.find.return_value.limit.return_value = [self.row]
        self.product(self.row)["policy_version"] = 99
        response = client.post("/flight-list", json=query,
                               base_url="https://localhost")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"flights": {}})
        upstream.assert_not_called()

    def test_export_route_auth_scope_and_archive(self):
        import io
        from test_plot_analysis import feature
        app, client, col, upstream = self.cache_fixture()
        body = {"flight_id": FLIGHT, "features": [
            feature("one", [[0,0],[1,0],[1,1],[0,1],[0,0]])]}
        origin = "https://localhost"
        col.find.reset_mock()
        self.assertEqual(app.test_client().post("/export-images", json=body,
                                                base_url=origin).status_code, 401)
        self.assertEqual(client.post("/export-images",
            json=body | {"flight_id":"other"}, base_url=origin).status_code, 404)
        self.assertEqual(client.post("/export-images",
            json=body | {"features":[]}, base_url=origin).status_code, 400)
        col.find.assert_not_called()
        with patch("demo_app.export_plot_images") as export:
            export.return_value = io.BytesIO(b"zip fixture")
            response = client.post("/export-images", json=body, base_url=origin)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "application/zip")
            self.assertIn("plot_images.zip", response.headers["Content-Disposition"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.data, b"zip fixture")
            self.assertEqual(export.call_args.args[0], self.file)
            response.close()
            col.find.return_value.limit.return_value = []
            self.assertEqual(client.post("/export-images", json=body,
                                         base_url=origin).status_code, 404)
            export.assert_called_once()
        upstream.assert_not_called()

    def test_grid_route_auth_scope_and_metadata(self):
        app, client, col, upstream = self.cache_fixture()
        from test_plot_analysis import payload, feature
        body = payload([feature("one", [[0,0],[1,0],[1,1],[0,1],[0,0]])])
        body["flight_id"] = FLIGHT
        url = "/set-grid"
        origin = "https://localhost"
        col.find.reset_mock()
        self.assertEqual(app.test_client().post(url, json=body, base_url=origin).status_code, 401)
        self.assertEqual(client.post(url, json=body | {"flight_id":"other"}, base_url=origin).status_code, 404)
        self.assertEqual(client.post(url, json=body | {"field_features":{}}, base_url=origin).status_code, 400)
        col.find.assert_not_called()
        self.assertEqual(client.post(url, json=body, base_url=origin).status_code, 422)
        with patch("demo_app.resolve_analysis_paths") as resolve, patch("demo_app.analyze_plots") as analyze:
            analyze.return_value = (body["coordinate_features"], {"policy":"test"})
            response = client.post(url, json=body, base_url=origin)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["field_features"]["harvest_date"], "2024-07-30")
            self.assertEqual(response.json["features"]["features"][0]["id"], "one")
            self.assertNotIn("cog_path", response.json["flight_details"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            resolve.assert_called_once()
            analyze.assert_called_once()
            col.find.return_value.limit.return_value = []
            self.assertEqual(client.post(url, json=body, base_url=origin).status_code, 404)
            analyze.assert_called_once()
        upstream.assert_not_called()

    def test_tile_cache_revalidation(self):
        app, client, col, upstream = self.cache_fixture()
        url = BASE + "/tiles/18/73042/103669.png"
        first = client.get(url, base_url="https://localhost")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers["Cache-Control"],
                         "private, max-age=0, must-revalidate")
        self.assertIn("Cookie", first.vary)
        etag = first.headers["ETag"]
        self.assertTrue(etag.startswith('W/"'))
        upstream.assert_called_once()
        col.find.reset_mock()

        cached = client.get(url, headers={"If-None-Match": etag},
                            base_url="https://localhost")
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.data, b"")
        self.assertEqual(cached.headers["ETag"], etag)
        self.assertEqual(cached.headers["Cache-Control"],
                         first.headers["Cache-Control"])
        self.assertIn("Cookie", cached.vary)
        upstream.assert_called_once()
        col.find.assert_called_once()

        # Weak comparison also accepts the corresponding strong validator.
        cached = client.get(url, headers={"If-None-Match": '"other", ' + etag[2:]},
                            base_url="https://localhost")
        self.assertEqual(cached.status_code, 304)
        upstream.assert_called_once()

        # An identical request without a validator is not a cache hit.
        self.assertEqual(client.get(url, base_url="https://localhost").status_code, 200)
        self.assertEqual(upstream.call_count, 2)

    def test_tile_cache_invalidation_and_access(self):
        app, client, col, upstream = self.cache_fixture()
        url = BASE + "/tiles/18/73042/103669.png"
        first = client.get(url, base_url="https://localhost")
        headers = {"If-None-Match": first.headers["ETag"]}
        self.assertEqual(first.status_code, 200)
        denied = app.test_client().get(url, headers=headers, base_url="https://localhost")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.headers["Cache-Control"], "no-store")
        self.assertNotIn("ETag", denied.headers)
        upstream.assert_called_once()

        for rows in ([], [self.row, self.row]):
            col.find.return_value.limit.return_value = rows
            missing = client.get(url, headers=headers, base_url="https://localhost")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.headers["Cache-Control"], "no-store")
            self.assertNotIn("ETag", missing.headers)
        col.find.return_value.limit.return_value = [self.row]
        self.file.unlink()
        missing = client.get(url, headers=headers, base_url="https://localhost")
        self.assertEqual(missing.status_code, 404)
        upstream.assert_called_once()
        self.file.write_bytes(b"test")

        self.product(self.row)["sha256"] = "e" * 64
        changed = client.get(url, headers=headers, base_url="https://localhost")
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed.headers["ETag"], first.headers["ETag"])
        with patch("demo_app.TILE_RENDER_VERSION", "test-render-v2"):
            changed_again = client.get(url, headers={"If-None-Match": changed.headers["ETag"]},
                                       base_url="https://localhost")
        self.assertEqual(changed_again.status_code, 200)
        self.assertNotEqual(changed_again.headers["ETag"], changed.headers["ETag"])
        other_tile = client.get(BASE + "/tiles/18/73043/103669.png",
                                headers=headers, base_url="https://localhost")
        self.assertEqual(other_tile.status_code, 200)
        self.assertNotEqual(other_tile.headers["ETag"], first.headers["ETag"])
        self.assertEqual(upstream.call_count, 4)

    def test_tile_cache_unknown_tile_and_eviction(self):
        _, client, _, upstream = self.cache_fixture()
        urls = [BASE + f"/tiles/18/{x}/103669.png" for x in (73042, 73043, 73044)]
        with patch("demo_app.MAX_TILE_VALIDATORS", 2):
            first = client.get(urls[0], base_url="https://localhost")
            etag = first.headers["ETag"]
            for url in urls[1:]:
                self.assertEqual(client.get(url, base_url="https://localhost").status_code, 200)
            self.assertEqual(upstream.call_count, 3)
            # Eviction is a performance miss, not a correctness failure.
            result = client.get(urls[0], headers={"If-None-Match": etag},
                                base_url="https://localhost")
            self.assertEqual(result.status_code, 304)
            self.assertEqual(upstream.call_count, 4)

        upstream.side_effect = HTTPError("http://localhost", 404, "Not found",
                                         {}, BytesIO(b""))
        unknown = BASE + "/tiles/18/73045/103669.png"
        result = client.get(unknown, headers={"If-None-Match": "*"},
                            base_url="https://localhost")
        self.assertEqual(result.status_code, 404)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.assertNotIn("ETag", result.headers)
        self.assertEqual(upstream.call_count, 5)
        result = client.get(unknown, headers={"If-None-Match": "*"},
                            base_url="https://localhost")
        self.assertEqual(result.status_code, 404)
        self.assertEqual(upstream.call_count, 6)

    def test_non_tile_responses_are_not_cached(self):
        _, client, _, upstream = self.cache_fixture()
        for url in ("/ping", "/flight-list", BASE + "/tiles/18/999999/0.png"):
            result = client.get(url, base_url="https://localhost")
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            self.assertNotIn("ETag", result.headers)
        upstream.assert_not_called()


    def test_invitation_sign_in(self):
        with patch("demo_app.time.time", return_value=1000):
            app, _, _, _ = self.cache_fixture("f" * 64, "2000")
            client = app.test_client()
            origin = "https://localhost"
            self.assertEqual(client.get("/ping", base_url=origin).status_code, 401)
            page = client.get("/invite", base_url=origin)
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"location.hash.slice(1)", page.data)
            self.assertIn(b"history.replaceState", page.data)
            self.assertNotIn(b"f" * 64, page.data)
            self.assertEqual(page.headers["Cache-Control"], "no-store")
            self.assertEqual(page.headers["Referrer-Policy"], "no-referrer")
            self.assertIn("script-src 'nonce-", page.headers["Content-Security-Policy"])
            self.assertEqual(client.get("/invite?token=bad", base_url=origin).status_code, 404)
            self.assertEqual(client.post("/invite", data={"token": "e" * 64},
                                         base_url=origin).status_code, 401)
            self.assertEqual(client.get("/ping", base_url=origin).status_code, 401)
            result = client.post("/invite", data={"token": "f" * 64}, base_url=origin)
            self.assertEqual(result.status_code, 303)
            self.assertEqual(result.headers["Location"], "./")
            cookie = result.headers["Set-Cookie"]
            for attr in ("Secure", "HttpOnly", "SameSite=Strict", "Max-Age=1000"):
                self.assertIn(attr, cookie)
            self.assertNotIn("Path=", cookie)
            self.assertNotIn("Domain=", cookie)
            self.assertEqual(client.get("/ping", base_url=origin).status_code, 200)
            self.assertEqual(client.get("/flight-list", base_url=origin).status_code, 200)
            second = app.test_client()
            self.assertEqual(second.post("/invite", data={"token": "f" * 64},
                                         base_url=origin).status_code, 303)
            self.assertEqual(second.get("/ping", base_url=origin).status_code, 200)
            self.assertEqual(app.test_client().get("/ping", base_url=origin).status_code, 401)
            with patch("demo_app.time.time", return_value=2000):
                self.assertEqual(client.get("/ping", base_url=origin).status_code, 401)
                self.assertEqual(second.get("/ping", base_url=origin).status_code, 401)
                self.assertEqual(client.post("/invite", data={"token": "f" * 64},
                                             base_url=origin).status_code, 404)
                self.assertEqual(client.get("/invite", base_url=origin).status_code, 404)

    def test_invitation_disabled(self):
        app, owner, _, _ = self.cache_fixture()
        client = app.test_client()
        origin = "https://localhost"
        self.assertEqual(client.get("/invite", base_url=origin).status_code, 404)
        self.assertEqual(client.post("/invite", data={"token": "f" * 64},
                                     base_url=origin).status_code, 404)
        self.assertEqual(owner.get("/ping", base_url=origin).status_code, 200)


if __name__ == "__main__":
    unittest.main()
