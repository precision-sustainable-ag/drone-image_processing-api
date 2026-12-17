"""Route-level tests of the opt-in, explicitly scoped Atlas sandbox."""
import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from demo_app import create_app, flight_scope
from publication_readiness import INDICES, SOURCE
from test_plot_analysis import feature, payload

ORG = "00000000-0000-4000-8000-000000000001"
A = "00000000-0000-4000-8000-000000000002"
B = "00000000-0000-4000-8000-000000000003"
OTHER = "00000000-0000-4000-8000-000000000004"
ORIGIN = "https://localhost"


class SandboxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        frontend = self.root / "frontend"
        frontend.mkdir()
        self.rows = {
            A: self.make_row(A, "101", 16, 10, "a"),
            B: self.make_row(B, "102", 17, 30, "b"),
            OTHER: self.make_row(OTHER, "103", 16, 10, "c"),
        }
        self.records = {key: [row] for key, row in self.rows.items()}
        self.settings = {
            "VIEWER_DEMO_ORGANIZATION_ID": ORG,
            "VIEWER_SANDBOX_FLIGHT_JOBS": json.dumps({A: "101", B: "102"}),
            "VIEWER_SANDBOX_PASSWORD": "e" * 32,
            "TILER_SERVICE_TOKEN": "f" * 64,
            "TILER_INTERNAL_URL": "http://127.0.0.1:8123",
        }
        config = {
            "storage_path": str(self.root), "frontend_dir": str(frontend),
            "database_details": {"connection_string": "mongodb://localhost",
                "database": "drone-pilot-atlas-sandbox",
                "collection": "flight-information"},
        }
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, self.settings, clear=True))
        stack.enter_context(patch("config.config", config))
        mongo = stack.enter_context(patch("demo_app.MongoClient"))
        opener = stack.enter_context(patch("demo_app.build_opener"))
        self.collection = mongo.return_value.__getitem__.return_value.__getitem__.return_value

        def find(query, projection):
            # The database must never be queried using a client-derived scope.
            self.assertEqual(query, {"organization_id": ORG,
                                     "flight_id": query["flight_id"]})
            self.assertIn(query["flight_id"], (A, B))
            self.assertEqual(projection, {"_id": 0})
            cursor = MagicMock()
            cursor.limit.side_effect = lambda n: self.records[query["flight_id"]][:n]
            return cursor

        self.collection.find.side_effect = find
        self.upstream = opener.return_value.open
        self.raster = MagicMock()
        self.raster.status = 200
        self.raster.headers.get_content_type.return_value = "image/png"
        self.raster.read.return_value = b"\x89PNG\r\n\x1a\n"
        self.upstream.return_value.__enter__.return_value = self.raster
        self.app = create_app()
        self.app.testing = True
        self.client = self.app.test_client()
        login = self.client.post("/login", data={"username": "viewer",
            "password": self.settings["VIEWER_SANDBOX_PASSWORD"]}, base_url=ORIGIN)
        self.assertEqual(login.status_code, 303)

    def make_row(self, flight, job, day, coord, char):
        now = datetime(2024, 5, day, tzinfo=timezone.utc)
        relative = f"publication/orthophoto/v1/{char * 64}/odm_orthophoto_cog.tif"
        signatures = {}
        for key, path in {"orthophoto": SOURCE, **INDICES, "cog": relative}.items():
            path = self.root / "site-id" / ORG / "flights" / flight / path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(key.encode())
            info = path.stat()
            signatures[key] = {"size_bytes": info.st_size,
                "mtime_ns": str(info.st_mtime_ns), "ctime_ns": str(info.st_ctime_ns)}
        return {
            "organization_id": ORG, "flight_id": flight,
            "mission_start_time": now, "display_name": flight,
            "flight_bounding_box_3857": [
                [coord, coord], [coord+10, coord],
                [coord+10, coord+10], [coord, coord+10]],
            "status": "processed", "processing": {"slurm_job_id": job},
            "stages": {"odm": {"state": "succeeded"},
                       "ortho_intel": {"state": "succeeded"}},
            "artifacts": {"orthophoto": SOURCE, "vegetation_indices": dict(INDICES)},
            "publication": {
                "schema_version": 1, "state": "ready", "slurm_job_id": job,
                "ready_at": now, "validation_signatures": signatures,
                "products": {"orthophoto": {
                    "schema_version": 1, "policy_version": 1, "format": "cog",
                    "relative_path": relative, "sha256": "d" * 64,
                    "size_bytes": signatures["cog"]["size_bytes"],
                    "source": {"relative_path": SOURCE, "sha256": char * 64,
                               "size_bytes": signatures["orthophoto"]["size_bytes"],
                               "mtime_ns": signatures["orthophoto"]["mtime_ns"]},
                    "spatial": {"crs": "EPSG:32617", "width": 1024, "height": 1024,
                                "bounds_wgs84": [-80, 35, -79, 36], "overviews": [2]},
                    "validated_at": now, "published_at": now,
                }},
            },
        }

    def get(self, path, **kwargs):
        return self.client.get(path, base_url=ORIGIN, **kwargs)

    def post(self, path, body):
        return self.client.post(path, json=body, base_url=ORIGIN)

    def path(self, flight):
        return f"/tiler/flights/{flight}/orthophoto/tiles/1/0/0.png"

    def catalog(self):
        response = self.get("/flight-list")
        self.assertEqual(response.status_code, 200)
        return response.json["flights"]

    def test_catalog_and_filters(self):
        self.assertEqual(self.get("/ping").json["mode"], "atlas-sandbox")
        self.assertEqual(set(self.catalog()), {A, B})
        polygon = [[[5, 5], [45, 5], [45, 45], [5, 45]]]
        body = {"start_date": "2024-05-16", "end_date": "2024-05-17",
                "polygon_coordinates": polygon}
        self.assertEqual(set(self.post("/flight-list", body).json["flights"]), {A, B})
        self.assertEqual(set(self.post("/flight-list", body | {
            "end_date": "2024-05-16"}).json["flights"]), {A})
        self.assertEqual(set(self.post("/flight-list", body | {
            "polygon_coordinates": [[[30, 30], [40, 30], [40, 40], [30, 40]]]
        }).json["flights"]), {B})
        for flight, details in self.catalog().items():
            self.assertEqual(details["flight_id"], flight)
            self.assertNotIn("publication", details)

    def test_strict_scope_config(self):
        for raw in ("", "[]", "{}", "null", "not-json",
                    '{"' + A + '":"101","' + A + '":"102"}'):
            with self.subTest(raw=raw), patch.dict(os.environ, {
                    "VIEWER_SANDBOX_FLIGHT_JOBS": raw}):
                with self.assertRaises(ValueError):
                    flight_scope()
        for scope in ({A: 101}, {A: "bad"}, {"../outside": "1"}):
            with self.subTest(scope=scope), patch.dict(os.environ, {
                    "VIEWER_SANDBOX_FLIGHT_JOBS": json.dumps(scope)}):
                with self.assertRaises(ValueError):
                    create_app()
        for variable in ("VIEWER_DEMO_PASSWORD", "VIEWER_DEMO_FLIGHT_ID",
                         "VIEWER_DEMO_INVITE_TOKEN"):
            with self.subTest(variable=variable), patch.dict(os.environ, {
                    variable: "legacy"}):
                with self.assertRaises(ValueError):
                    create_app()
        self.assertEqual(self.get("/invite").status_code, 404)

    def test_sandbox_invitation_retains_scope_and_expires(self):
        token = "a" * 64
        with patch.dict(os.environ, {"VIEWER_SANDBOX_INVITE_TOKEN": token,
                                    "VIEWER_SANDBOX_INVITE_EXPIRY": "2000"}), patch("demo_app.time.time", return_value=1000):
            app = create_app()
            client = app.test_client()
            self.assertEqual(client.get("/flight-list", base_url=ORIGIN).status_code, 401)
            page = client.get("/invite", base_url=ORIGIN)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(token.encode(), page.data)
            self.assertEqual(client.post("/invite", data={"token": "b" * 64},
                                         base_url=ORIGIN).status_code, 401)
            response = client.post("/invite", data={"token": token}, base_url=ORIGIN)
            self.assertEqual(response.status_code, 303)
            for attribute in ("Secure", "HttpOnly", "SameSite=Strict", "Max-Age=1000"):
                self.assertIn(attribute, response.headers["Set-Cookie"])
            self.assertEqual(set(client.get("/flight-list", base_url=ORIGIN).json["flights"]), {A, B})
            self.collection.find.reset_mock()
            self.assertEqual(client.get(self.path(OTHER), base_url=ORIGIN).status_code, 404)
            self.collection.find.assert_not_called()
            with patch("demo_app.time.time", return_value=2000):
                self.assertEqual(client.get("/flight-list", base_url=ORIGIN).status_code, 401)
                self.assertEqual(client.post("/invite", data={"token": token},
                                             base_url=ORIGIN).status_code, 404)

    def test_invalid_sandbox_invitation_configuration(self):
        for settings in ({"VIEWER_SANDBOX_INVITE_TOKEN": "a" * 64},
                         {"VIEWER_SANDBOX_INVITE_EXPIRY": "2000"},
                         {"VIEWER_SANDBOX_INVITE_TOKEN": "invalid",
                          "VIEWER_SANDBOX_INVITE_EXPIRY": "2000"}):
            with self.subTest(settings=settings), patch.dict(os.environ, settings):
                with self.assertRaises(ValueError):
                    create_app()

    def test_unauthorized_requests_never_query(self):
        self.collection.find.reset_mock()
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get("/flight-list", base_url=ORIGIN).status_code, 401)
        self.assertEqual(anonymous.get(self.path(A), base_url=ORIGIN).status_code, 401)
        self.assertEqual(self.get(self.path(OTHER)).status_code, 404)
        self.assertEqual(self.get(self.path(A) + "?artifact=bad").status_code, 404)
        for flight in (OTHER, [], {}, None):
            for path, body in (("/set-grid", {"flight_id": flight}),
                               ("/export-images", {"flight_id": flight, "features": []})):
                self.assertEqual(self.post(path, body).status_code, 404)
        self.collection.find.assert_not_called()
        self.upstream.assert_not_called()

    def test_duplicate_stale_wrong_job_or_wrong_identity(self):
        original = self.rows[B]
        variants = [[], [original, original]]
        for field, value in (("publication", {}), ("processing", {"slurm_job_id": "999"}),
                             ("flight_id", A), ("organization_id", OTHER)):
            row = copy.deepcopy(original)
            row[field] = value
            variants.append([row])
        for records in variants:
            with self.subTest(records=len(records)):
                self.records[B] = records
                self.assertEqual(set(self.catalog()), {A})
                self.assertEqual(self.get(self.path(B)).status_code, 404)
        self.upstream.assert_not_called()

    def test_each_tile_scoped_and_revalidated_before_304(self):
        etags = {}
        for flight in (A, B):
            result = self.get(self.path(flight))
            self.assertEqual(result.status_code, 200)
            etags[flight] = result.headers["ETag"]
            query = parse_qs(urlsplit(self.upstream.call_args.args[0].full_url).query)
            self.assertEqual(query["organization_id"], [ORG])
            self.assertEqual(query["flight_id"], [flight])
        self.assertNotEqual(etags[A], etags[B])
        self.assertEqual(self.get(self.path(B), headers={
            "If-None-Match": etags[B]}).status_code, 304)
        # A changed GLI file invalidates the entire publication, even a cached tile.
        path = self.root / "site-id" / ORG / "flights" / B / INDICES["gli"]
        path.write_bytes(b"changed")
        response = self.get(self.path(B), headers={"If-None-Match": etags[B]})
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("ETag", response.headers)
        self.assertEqual(set(self.catalog()), {A})
        self.assertEqual(self.get(self.path(A), headers={
            "If-None-Match": etags[A]}).status_code, 304)
        self.assertEqual(self.upstream.call_count, 2)

    def test_metadata_scope(self):
        self.raster.headers.get_content_type.return_value = "application/json"
        self.raster.read.return_value = json.dumps({
            "geographic_bounds": [-80, 35, -79, 36], "minzoom": 1, "maxzoom": 20,
            "crs": "EPSG:32617", "width": 1024, "height": 1024, "band_count": 4
        }).encode()
        for flight in (A, B):
            result = self.get(f"/tiler/flights/{flight}/orthophoto/metadata")
            self.assertEqual(result.status_code, 200)
            query = parse_qs(urlsplit(self.upstream.call_args.args[0].full_url).query)
            self.assertEqual(query["flight_id"], [flight])

    def test_analysis_and_export_use_selected_flight(self):
        features = [feature("one", [[0,0],[1,0],[1,1],[0,1],[0,0]])]
        with patch("demo_app.resolve_analysis_paths") as resolve, \
                patch("demo_app.analyze_plots") as analyze, \
                patch("demo_app.export_plot_images") as export:
            for flight in (B, A):
                body = payload(features)
                body["flight_id"] = flight
                analyze.return_value = (body["coordinate_features"], {"policy": "test"})
                result = self.post("/set-grid", body)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json["flight_details"]["flight_id"], flight)
                self.assertEqual(resolve.call_args.args[0]["flight_id"], flight)
                export.return_value = io.BytesIO(b"zip fixture")
                result = self.post("/export-images", {"flight_id": flight, "features": features})
                self.assertEqual(result.status_code, 200)
                expected = (self.root / "site-id" / ORG / "flights" / flight /
                            self.rows[flight]["publication"]["products"]["orthophoto"]["relative_path"])
                self.assertEqual(export.call_args.args[0], expected)
                result.close()
            self.rows[B]["publication"]["state"] = "pending"
            self.assertEqual(self.post("/set-grid", payload(features) | {
                "flight_id": B}).status_code, 404)
            self.assertEqual(self.post("/export-images", {
                "flight_id": B, "features": features}).status_code, 404)
            self.assertEqual(analyze.call_count, 2)
            self.assertEqual(export.call_count, 2)


if __name__ == "__main__":
    unittest.main()
