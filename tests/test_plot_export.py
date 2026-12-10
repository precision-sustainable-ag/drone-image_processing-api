import io
import unittest
import zipfile
from unittest.mock import patch

import numpy as np
from PIL import Image

from plot_analysis import InvalidGrid
from plot_export import export_plot_images, image_name
import test_plot_analysis


class PlotExportTests(unittest.TestCase):
    def setUp(self):
        # Reuse the independently defined small RGBA fixture without
        # importing its TestCase into this module's discovery namespace.
        fixture = test_plot_analysis.PlotAnalysisTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture

    def test_rotated_image_mask_and_safe_name(self):
        f = self.fixture.diamond()
        f["properties"]["name"] = "../Rye / plot"
        with export_plot_images(self.fixture.paths["orthophoto"], [f]) as archive:
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(z.namelist(), ["plot_00001_Rye_plot.png"])
                with Image.open(io.BytesIO(z.read(z.namelist()[0]))) as img:
                    self.assertEqual(img.mode, "RGBA")
                    rgba = np.array(img)
        self.assertEqual(np.count_nonzero(rgba[:,:,3]), 4)
        self.assertEqual(np.count_nonzero(rgba[:,:,3] == 128), 1)
        self.assertTrue(np.all(rgba[rgba[:,:,3] == 0] == 0))

    def test_budget_rejects_before_export(self):
        with patch("plot_export.MAX_IMAGE_PIXELS", 1):
            with self.assertRaises(InvalidGrid):
                export_plot_images(self.fixture.paths["orthophoto"],
                                   [self.fixture.diamond()])
        with patch("plot_export.MAX_ARCHIVE_BYTES", 1):
            with self.assertRaises(InvalidGrid):
                export_plot_images(self.fixture.paths["orthophoto"],
                                   [self.fixture.diamond()])


if __name__ == "__main__":
    unittest.main()
