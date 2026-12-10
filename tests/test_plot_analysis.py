import copy
import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from rasterio.warp import transform_geom

from plot_analysis import (analyze_plots, parse_grid, InvalidGrid,
                           UnavailableRaster, resolve_analysis_paths)


def feature(key, ring, number=1):
    return {"type": "Feature", "id": key, "geometry": {
        "type": "Polygon", "coordinates": [ring]},
        "properties": {"id": key, "name": "Plot " + str(number), "plot_num": number}}


def payload(features):
    return {"flight_id": "test", "coordinate_features": {
        "type": "FeatureCollection", "features": features},
        "field_features": {"crop_type": "Rye", "lead_scientist": "Test",
                           "planting_date": "2024-05-01", "harvest_date": "2024-07-30"},
        "grid_dimensions": {"rows": 1, "cols": 2},
        "data_collection_method": {"pattern": "st", "start_point": "tl"}}


class PlotAnalysisTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = {key: self.root / (key + ".tif")
                      for key in ("orthophoto", "gli", "vari")}
        self.transform = from_origin(600000, 3900000, 1, 1)
        self.crs = "EPSG:32617"
        self.profile = dict(driver="GTiff", width=5, height=5, transform=self.transform,
                            crs=self.crs)
        rgb = np.ones((4, 5, 5), dtype="uint8") * 255
        rgb[3, 2, 2] = 0
        rgb[3, 1, 2] = 128
        with rasterio.open(self.paths["orthophoto"], "w", count=4, dtype="uint8",
                           **self.profile) as ds:
            ds.write(rgb)
            ds.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue,
                              ColorInterp.alpha)
        # Diamond contains exactly 5 pixel centers. Outside values would bias
        # a bounding-box mean. Center alpha=0; upper neighbor is partial alpha.
        gli = np.full((5, 5), 99, dtype="float32")
        gli[1, 2], gli[2, 1], gli[2, 2], gli[2, 3], gli[3, 2] = 1, 2, 100, np.nan, 3
        vari = np.full((5, 5), 99, dtype="float32")
        vari[1, 2], vari[2, 1], vari[2, 2], vari[2, 3], vari[3, 2] = 4, -9999, 100, 8, 12
        for key, data in (("gli", gli), ("vari", vari)):
            with rasterio.open(self.paths[key], "w", count=1, dtype="float32",
                               nodata=-9999, **self.profile) as ds:
                ds.write(data, 1)

    def projected_feature(self, key, ring, number=1):
        f = feature(key, ring, number)
        f["geometry"] = transform_geom(self.crs, "EPSG:4326", f["geometry"])
        # JSON round trip ensures request representation is lists, not tuples.
        import json
        return json.loads(json.dumps(f))

    def diamond(self):
        return self.projected_feature("diamond", [
            [600002.5, 3899999.1], [600003.9, 3899997.5],
            [600002.5, 3899995.9], [600001.1, 3899997.5],
            [600002.5, 3899999.1]])

    def test_polygon_alpha_nodata_nan_and_stable_identity(self):
        outside = self.projected_feature("outside", [
            [600020,3900020],[600021,3900020],[600021,3900021],
            [600020,3900021],[600020,3900020]], 2)
        features, _ = parse_grid(payload([outside, self.diamond()]))
        result, provenance = analyze_plots(self.paths, features, "a" * 64)
        a, b = result["features"]
        self.assertEqual(a["id"], "outside")
        self.assertIsNone(a["properties"]["gli"])
        self.assertEqual(b["id"], "diamond")
        self.assertAlmostEqual(b["properties"]["gli"], 2)
        self.assertAlmostEqual(b["properties"]["vari"], 8)
        self.assertEqual(b["properties"]["analysis_counts"], {
            "polygon_pixels_in_raster": 5, "alpha_valid_pixels": 4,
            "gli_valid_pixels": 3, "vari_valid_pixels": 3})
        self.assertEqual(provenance["crs"], self.crs)

    def test_provenance_preserves_exact_nanosecond_timestamps(self):
        import json
        import os
        timestamp = 1796054837214086701
        os.utime(self.paths["gli"], ns=(timestamp, timestamp))
        _, provenance = analyze_plots(self.paths, [self.diamond()], "a" * 64)
        actual = self.paths["gli"].stat().st_mtime_ns
        self.assertGreater(actual, 2**53 - 1)
        restored = json.loads(json.dumps(provenance))
        self.assertEqual(restored["artifacts"]["gli"]["mtime_ns"], str(actual))

    def test_alignment_mismatch_fails_closed(self):
        profile = dict(self.profile, transform=from_origin(600001, 3900000, 1, 1))
        with rasterio.open(self.paths["vari"], "w", count=1, dtype="float32", **profile) as ds:
            ds.write(np.zeros((5,5), dtype="float32"), 1)
        with self.assertRaises(UnavailableRaster):
            analyze_plots(self.paths, [self.diamond()], "a" * 64)

    def test_grid_validation_and_budget(self):
        from unittest.mock import patch
        f = self.diamond()
        for invalid in (payload([f,f]), payload([dict(f, geometry={"type":"Point","coordinates":[0,0]})])):
            with self.assertRaises(InvalidGrid):
                parse_grid(invalid)
        with patch("plot_analysis.MAX_WINDOW_PIXELS", 1):
            with self.assertRaises(InvalidGrid):
                analyze_plots(self.paths, [f], "a" * 64)

    def test_artifact_resolution_rejects_wrong_paths_and_symlinks(self):
        from plot_analysis import SOURCE_PATH, INDEX_PATHS
        row = {"organization_id":"org","flight_id":"flight",
               "artifacts":{"orthophoto":SOURCE_PATH,"vegetation_indices":dict(INDEX_PATHS)}}
        base = self.root / "site-id/org/flights/flight"
        for relative in [SOURCE_PATH, *INDEX_PATHS.values()]:
            p = base / relative
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"fixture")
        self.assertEqual(resolve_analysis_paths(row,self.root)["gli"],base/INDEX_PATHS["gli"])
        bad = copy.deepcopy(row)
        bad["artifacts"]["vegetation_indices"]["gli"] = "../bad.tif"
        with self.assertRaises(UnavailableRaster):
            resolve_analysis_paths(bad,self.root)
        p = base / INDEX_PATHS["gli"]
        p.unlink()
        p.symlink_to(self.paths["gli"])
        with self.assertRaises(UnavailableRaster):
            resolve_analysis_paths(row,self.root)


if __name__ == "__main__":
    unittest.main()
