"""Synthetic publication-contract tests; no MongoDB or real rasters."""
import copy
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from publication_readiness import (
    INDICES, SOURCE, PublicationNotReady, validate_publication,
)

ORG = "00000000-0000-4000-8000-000000000001"
FLIGHT = "00000000-0000-4000-8000-000000000002"
HASH = "a" * 64
COG = f"publication/orthophoto/v1/{HASH}/odm_orthophoto_cog.tif"
PATHS = {"orthophoto": SOURCE, **INDICES, "cog": COG}


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.flight_root = self.root / "site-id" / ORG / "flights" / FLIGHT
        signatures = {}
        for key, relative in PATHS.items():
            path = self.flight_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(key.encode())
            info = path.stat()
            signatures[key] = {
                "size_bytes": info.st_size,
                "mtime_ns": str(info.st_mtime_ns),
                "ctime_ns": str(info.st_ctime_ns),
            }
        now = datetime.now(timezone.utc)
        self.row = {
            "organization_id": ORG, "flight_id": FLIGHT,
            "status": "processed", "processing": {"slurm_job_id": "123"},
            "stages": {"odm": {"state": "succeeded"},
                       "ortho_intel": {"state": "succeeded"}},
            "artifacts": {"orthophoto": SOURCE, "vegetation_indices": dict(INDICES)},
            "publication": {
                "schema_version": 1, "state": "ready", "slurm_job_id": "123",
                "ready_at": now, "validation_signatures": signatures,
                "products": {"orthophoto": {
                    "schema_version": 1, "policy_version": 1, "format": "cog",
                    "relative_path": COG, "sha256": "b" * 64,
                    "size_bytes": signatures["cog"]["size_bytes"],
                    "source": {"relative_path": SOURCE, "sha256": HASH,
                               "size_bytes": signatures["orthophoto"]["size_bytes"],
                               "mtime_ns": signatures["orthophoto"]["mtime_ns"]},
                    "spatial": {"crs": "EPSG:32617", "width": 1024,
                                "height": 1024, "bounds_wgs84": [-80, 35, -79, 36],
                                "overviews": [2]},
                    "validated_at": now, "published_at": now,
                }},
            },
        }

    def reject(self, row):
        with self.assertRaises(PublicationNotReady):
            validate_publication(row, self.root)

    def changed(self, path, value):
        row = copy.deepcopy(self.row)
        target = row
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        return row

    def test_valid(self):
        self.assertEqual(validate_publication(self.row, self.root),
                         {"organization_id": ORG, "flight_id": FLIGHT,
                          "artifact": COG})

    def test_legacy_descriptor(self):
        row = copy.deepcopy(self.row)
        row["publication"] = {"products": row["publication"]["products"]}
        self.reject(row)

    def test_processing_and_envelope(self):
        for path, value in [
            (("status",), "pending"),
            (("processing", "slurm_job_id"), "124"),
            (("processing", "slurm_job_id"), 123),
            (("stages", "odm", "state"), "failed"),
            (("stages", "ortho_intel", "state"), "pending"),
            (("publication", "state"), "pending"),
            (("publication", "schema_version"), 2),
            (("publication", "schema_version"), True),
            (("publication", "slurm_job_id"), "124"),
            (("publication", "ready_at"), None),
        ]:
            with self.subTest(path=path, value=value):
                self.reject(self.changed(path, value))

    def test_identity_and_artifact_paths(self):
        for path, value in [
            (("organization_id",), "../outside"),
            (("flight_id",), "../outside"),
            (("artifacts", "orthophoto"), "../outside.tif"),
            (("artifacts", "vegetation_indices", "gli"), "../outside.tif"),
            (("artifacts", "vegetation_indices"), {}),
        ]:
            with self.subTest(path=path):
                self.reject(self.changed(path, value))

    def test_product_metadata(self):
        prefix = ("publication", "products", "orthophoto")
        for suffix, value in [
            (("schema_version",), True), (("policy_version",), 2),
            (("format",), "tiff"), (("relative_path",), "../outside.tif"),
            (("sha256",), "invalid"), (("size_bytes",), True),
            (("size_bytes",), 100), (("validated_at",), None),
            (("published_at",), "2026-01-01"),
            (("source", "sha256"), "invalid"),
            (("source", "relative_path"), "../outside.tif"),
            (("source", "size_bytes"), 100),
            (("source", "mtime_ns"), "0"),
            (("spatial",), {}),
            (("spatial", "width"), False),
            (("spatial", "bounds_wgs84"), [0, 0, float("nan"), 1]),
            (("spatial", "overviews"), []),
        ]:
            with self.subTest(suffix=suffix):
                self.reject(self.changed(prefix + suffix, value))

    def test_missing_signatures(self):
        for key in PATHS:
            with self.subTest(key=key):
                row = copy.deepcopy(self.row)
                del row["publication"]["validation_signatures"][key]
                self.reject(row)

    def test_signature_fields(self):
        prefix = ("publication", "validation_signatures")
        for key in PATHS:
            for field in ("size_bytes", "mtime_ns", "ctime_ns"):
                with self.subTest(key=key, field=field):
                    recorded = self.row["publication"]["validation_signatures"][key][field]
                    value = int(recorded) + 1
                    if field != "size_bytes":
                        value = str(value)
                    self.reject(self.changed(prefix + (key, field), value))
        self.reject(self.changed(prefix + ("gli", "mtime_ns"), 123))
        self.reject(self.changed(prefix + ("gli", "size_bytes"), True))

    def test_same_size_changed_mtime(self):
        path = self.flight_root / INDICES["gli"]
        info = path.stat()
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns - 1000000000))
        self.reject(self.row)

    def test_missing_file(self):
        (self.flight_root / INDICES["vari"]).unlink()
        self.reject(self.row)

    def test_symlink_file(self):
        path = self.flight_root / COG
        target = path.with_name("other.tif")
        path.rename(target)
        path.symlink_to(target)
        self.reject(self.row)

    def test_symlink_parent(self):
        parent = (self.flight_root / INDICES["gli"]).parent
        target = parent.with_name("other")
        parent.rename(target)
        parent.symlink_to(target, target_is_directory=True)
        self.reject(self.row)

    def test_nonregular_file(self):
        path = self.flight_root / COG
        path.unlink()
        path.mkdir()
        self.reject(self.row)

    def test_malformed_rows(self):
        for row in (None, [], {}, {"organization_id": ORG}):
            with self.subTest(row=row):
                self.reject(row)


if __name__ == "__main__":
    unittest.main()
