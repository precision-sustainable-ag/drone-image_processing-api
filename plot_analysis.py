"""Bounded, read-only RGB plot statistics for the authorized Atlas fixture."""
import math
from contextlib import ExitStack
from datetime import date
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import ColorInterp
from rasterio.errors import WindowError
from rasterio.features import geometry_mask, geometry_window
from rasterio.warp import transform_geom
from rasterio.windows import Window
from shapely.geometry import shape, mapping

INDEX_PATHS = {"gli": "odm/veg_indices/gli_image.tif",
               "vari": "odm/veg_indices/vari_image.tif"}
SOURCE_PATH = "odm/code/odm_orthophoto/odm_orthophoto.tif"
MAX_BODY = 2 * 1024 * 1024
MAX_PLOTS = 10000
MAX_VERTICES = 100000
MAX_WINDOW_PIXELS = 500_000_000
CHUNK = 512
POLICY = "rgb-plot-mean-v1"


class InvalidGrid(ValueError):
    pass


class UnavailableRaster(ValueError):
    pass


def resolve_analysis_paths(row, root):
    """Use only the registered artifacts of the already authorized flight."""
    try:
        if (row["artifacts"]["orthophoto"] != SOURCE_PATH or
                row["artifacts"]["vegetation_indices"] != INDEX_PATHS):
            raise UnavailableRaster("RGB artifacts unavailable")
        base = root / "site-id" / row["organization_id"] / "flights" / row["flight_id"]
        paths = {"orthophoto": base / SOURCE_PATH,
                 **{key: base / value for key, value in INDEX_PATHS.items()}}
        for path in paths.values():
            if path.resolve(strict=True) != path or not path.is_file():
                raise UnavailableRaster("RGB artifacts unavailable")
        return paths
    except (KeyError, TypeError, OSError, RuntimeError):
        raise UnavailableRaster("RGB artifacts unavailable") from None


def _coord(p):
    return (isinstance(p, list) and len(p) == 2 and
            all(type(x) in (int, float) and abs(x) <= 180 and math.isfinite(x)
                for x in p) and abs(p[1]) < 85.05112878)


def parse_plot_features(collection):
    if (not isinstance(collection, dict) or collection.get("type") != "FeatureCollection"
            or set(collection) != {"type", "features"}
            or not isinstance(collection.get("features"), list)
            or not 1 <= len(collection["features"]) <= MAX_PLOTS):
        raise InvalidGrid("Expected a bounded WGS84 polygon collection")
    out = []
    seen_ids, seen_numbers = set(), set()
    vertices = 0
    for feature in collection["features"]:
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise InvalidGrid("Invalid plot feature")
        geom, props = feature.get("geometry"), feature.get("properties")
        if (not isinstance(geom, dict) or geom.get("type") != "Polygon"
                or set(geom) != {"type", "coordinates"} or not isinstance(props, dict)):
            raise InvalidGrid("Expected plot polygons")
        rings = geom["coordinates"]
        if not isinstance(rings, list) or not rings:
            raise InvalidGrid("Invalid plot rings")
        for ring in rings:
            if (not isinstance(ring, list) or len(ring) < 4
                    or not all(_coord(p) for p in ring) or ring[0] != ring[-1]):
                raise InvalidGrid("Invalid WGS84 plot coordinates")
            vertices += len(ring)
            if vertices > MAX_VERTICES:
                raise InvalidGrid("Too many plot vertices")
        poly = shape(geom)
        if not poly.is_valid or poly.is_empty or poly.area <= 0 or poly.bounds[2] - poly.bounds[0] >= 180:
            raise InvalidGrid("Invalid plot polygon")
        key, number, name = props.get("id"), props.get("plot_num"), props.get("name")
        if (not isinstance(key, str) or not 1 <= len(key) <= 128
                or key in seen_ids or feature.get("id", key) != key
                or type(number) is not int or not 1 <= number <= 2**53 - 1
                or number in seen_numbers or not isinstance(name, str) or len(name) > 256):
            raise InvalidGrid("Invalid or duplicate plot identity")
        seen_ids.add(key)
        seen_numbers.add(number)
        out.append({"type": "Feature", "id": key, "geometry": geom,
                    "properties": {"id": key, "plot_num": number, "name": name}})
    return out


def parse_grid(body):
    if not isinstance(body, dict) or set(body) != {
        "flight_id", "coordinate_features", "field_features",
        "data_collection_method", "grid_dimensions"
    }:
        raise InvalidGrid("Invalid grid request")
    out = parse_plot_features(body["coordinate_features"])
    method = body["data_collection_method"]
    dims = body["grid_dimensions"]
    if (not isinstance(method, dict) or set(method) != {"pattern", "start_point"}
            or method["pattern"] not in ("dh", "st")
            or method["start_point"] not in ("tl", "tr", "bl", "br")
            or not isinstance(dims, dict) or set(dims) != {"rows", "cols"}
            or any(type(v) is not int or not 1 <= v <= MAX_PLOTS for v in dims.values())
            or dims["rows"] * dims["cols"] > MAX_PLOTS):
        raise InvalidGrid("Invalid grid settings")
    metadata = body["field_features"]
    allowed = {"crop_type", "lead_scientist", "planting_date", "harvest_date",
               "insect_data_collected", "insect_data_desc", "disease_data_collected",
               "disease_data_desc", "data_usage_desc"}
    if not isinstance(metadata, dict) or set(metadata) - allowed:
        raise InvalidGrid("Invalid study metadata")
    for key, value in metadata.items():
        if value is not None and (not isinstance(value, str) or len(value) > 4096):
            raise InvalidGrid("Invalid study metadata")
        if key in ("planting_date", "harvest_date") and value is not None:
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError:
                raise InvalidGrid("Invalid study date") from None
        if key in ("insect_data_collected", "disease_data_collected") and value not in (None, "yes", "no"):
            raise InvalidGrid("Invalid study metadata")
    for key in ("crop_type", "lead_scientist"):
        if not isinstance(metadata.get(key), str) or not metadata[key].strip():
            raise InvalidGrid("Required study metadata missing")
    return out, metadata


def _signature(path):
    stat = path.stat()
    # Nanosecond timestamps exceed JavaScript's safe integer range.
    return {"size_bytes": stat.st_size, "mtime_ns": str(stat.st_mtime_ns)}


def analyze_plots(paths, features, source_sha256):
    """Rasterio default polygon rasterization; alpha > 0, valid finite index.
    
    Window reads are bounded by CHUNK; a request-wide window budget is
    checked before sampling. Means are unweighted float64 sums / counts.
    """
    before = {key: _signature(path) for key, path in paths.items()}
    with rasterio.Env(GDAL_CACHEMAX=64 * 1024 * 1024), ExitStack() as stack:
        datasets = {key: stack.enter_context(rasterio.open(path))
                    for key, path in paths.items()}
        ortho = datasets["orthophoto"]
        if (ortho.crs is None or ortho.count != 4 or
                tuple(ortho.colorinterp) != (ColorInterp.red, ColorInterp.green,
                                             ColorInterp.blue, ColorInterp.alpha)):
            raise UnavailableRaster("Expected an RGBA source orthophoto")
        for key in INDEX_PATHS:
            ds = datasets[key]
            if (ds.count != 1 or ds.dtypes[0] != "float32" or
                    ds.crs != ortho.crs or ds.transform != ortho.transform
                    or ds.shape != ortho.shape):
                raise UnavailableRaster("Index raster alignment or format mismatch")
        prepared = []
        budget = 0
        for feature in features:
            geom = transform_geom("EPSG:4326", ortho.crs, feature["geometry"])
            poly = shape(geom)
            if not poly.is_valid or poly.is_empty or not all(map(math.isfinite, poly.bounds)):
                raise InvalidGrid("Invalid projected plot")
            try:
                win = geometry_window(ortho, [geom])
            except WindowError:
                win = None
            if win is not None:
                budget += int(win.width) * int(win.height)
                if budget > MAX_WINDOW_PIXELS:
                    raise InvalidGrid("Grid exceeds the analysis pixel budget")
            prepared.append((feature, geom, win))
        result = []
        for feature, geom, win in prepared:
            totals = dict.fromkeys(INDEX_PATHS, 0.0)
            counts = dict.fromkeys(INDEX_PATHS, 0)
            selected = covered = 0
            if win is not None:
                for row in range(int(win.row_off), int(win.row_off + win.height), CHUNK):
                    for col in range(int(win.col_off), int(win.col_off + win.width), CHUNK):
                        window = Window(col, row,
                            min(CHUNK, int(win.col_off + win.width) - col),
                            min(CHUNK, int(win.row_off + win.height) - row))
                        inside = geometry_mask([geom],
                            out_shape=(int(window.height), int(window.width)),
                            transform=ortho.window_transform(window),
                            all_touched=False, invert=True)
                        selected += int(np.count_nonzero(inside))
                        if not inside.any():
                            continue
                        valid = inside & (ortho.read(4, window=window) > 0)
                        covered += int(np.count_nonzero(valid))
                        if not valid.any():
                            continue
                        for key in INDEX_PATHS:
                            data = datasets[key].read(1, window=window, masked=True)
                            keep = valid & ~np.ma.getmaskarray(data) & np.isfinite(data.data)
                            counts[key] += int(np.count_nonzero(keep))
                            totals[key] += float(np.sum(data.data[keep], dtype=np.float64))
            props = dict(feature["properties"])
            props.update({key: totals[key] / counts[key] if counts[key] else None
                          for key in INDEX_PATHS})
            props["analysis_counts"] = {"polygon_pixels_in_raster": selected,
                "alpha_valid_pixels": covered, **{key + "_valid_pixels": counts[key]
                                                   for key in INDEX_PATHS}}
            result.append({**feature, "properties": props})
        provenance = {"policy": POLICY, "pixel_inclusion": "rasterio_all_touched_false",
                      "alpha_rule": "source_alpha_gt_zero",
                      "crs": ortho.crs.to_string(),
                      "source_sha256_registered": source_sha256,
                      "artifacts": before,
                      "index_identity": "registered_path_size_mtime_not_content_hash"}
    if before != {key: _signature(path) for key, path in paths.items()}:
        raise UnavailableRaster("Analysis artifacts changed during sampling")
    return {"type": "FeatureCollection", "features": result}, provenance
