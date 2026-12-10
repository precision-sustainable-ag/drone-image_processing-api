"""Read-only, native-resolution plot PNGs from the authorized published COG."""
import io
import re
import tempfile
import zipfile

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import ColorInterp
from rasterio.errors import WindowError
from rasterio.features import geometry_mask, geometry_window
from rasterio.warp import transform_geom
from shapely.geometry import shape

from plot_analysis import InvalidGrid, UnavailableRaster, _signature

MAX_IMAGE_PIXELS = 20_000_000
MAX_EXPORT_PIXELS = 300_000_000
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024


def image_name(feature):
    props = feature["properties"]
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", props["name"]).strip("_-")[:64]
    suffix = "_" + slug if slug else ""
    return f'plot_{props["plot_num"]:05d}{suffix}.png'


def export_plot_images(path, features):
    """Keep native RGBA values inside the polygon; zero all exterior pixels.

    PNGs are visual extracts, not georeferenced raster products. No resampling
    or arbitrary physical print-resolution metadata is applied.
    """
    archive = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        before = _signature(path)
        with rasterio.Env(GDAL_CACHEMAX=64 * 1024 * 1024), rasterio.open(path) as ds:
            if (ds.crs is None or ds.count != 4 or
                    ds.dtypes != ("uint8",) * 4 or
                    tuple(ds.colorinterp) != (ColorInterp.red, ColorInterp.green,
                                             ColorInterp.blue, ColorInterp.alpha)):
                raise UnavailableRaster("Expected an RGBA orthophoto")
            prepared = []
            total = 0
            for feature in features:
                geom = transform_geom("EPSG:4326", ds.crs, feature["geometry"])
                poly = shape(geom)
                if not poly.is_valid or poly.is_empty:
                    raise InvalidGrid("Invalid projected plot")
                try:
                    win = geometry_window(ds, [geom])
                except WindowError:
                    raise InvalidGrid("A plot is outside the orthophoto extent") from None
                pixels = int(win.width) * int(win.height)
                total += pixels
                if pixels > MAX_IMAGE_PIXELS or total > MAX_EXPORT_PIXELS:
                    raise InvalidGrid("Plot image export exceeds the pixel budget")
                prepared.append((feature, geom, win))
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
                for feature, geom, win in prepared:
                    data = ds.read(window=win)
                    inside = geometry_mask([geom],
                        out_shape=(int(win.height), int(win.width)),
                        transform=ds.window_transform(win),
                        invert=True, all_touched=False)
                    valid = inside & (data[3] > 0)
                    data[:, ~valid] = 0
                    rgba = np.moveaxis(data, 0, -1)
                    with io.BytesIO() as png:
                        Image.fromarray(rgba).save(png, format="PNG")
                        if archive.tell() + png.tell() > MAX_ARCHIVE_BYTES:
                            raise InvalidGrid("Plot image ZIP exceeds the size budget")
                        output.writestr(image_name(feature), png.getvalue())
            if archive.tell() > MAX_ARCHIVE_BYTES:
                raise InvalidGrid("Plot image ZIP exceeds the size budget")
        if before != _signature(path):
            raise UnavailableRaster("Orthophoto changed during export")
        archive.seek(0)
        return archive
    except BaseException:
        archive.close()
        raise
