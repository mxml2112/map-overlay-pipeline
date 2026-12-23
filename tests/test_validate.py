"""Every validate finding, triggered (positive) and not triggered (negative).

One good MBTiles is built per class; each test copies it and breaks exactly
one thing with plain SQL, the way a faulty exporter would.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import box_around, execute, marked_image, png_bytes, small_georef

from overlay import geo, tiler
from overlay.georef import GeoReference
from overlay.inspect import (extent_km, format_report, inspect_mbtiles,
                             opaque_extent_metres, parse_bounds, validate_mbtiles)
from overlay.mbtiles import MBTiles

WIDTH, HEIGHT = 256, 192


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._tmp.name)
        cls.good = cls.dir / "good.mbtiles"
        cls.georef = small_georef(WIDTH, HEIGHT)
        tiler.build_mbtiles(marked_image(WIDTH, HEIGHT), cls.georef, cls.good, name="Good")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def copy(self, source=None):
        target = self.dir / f"{self.id().rsplit('.', 1)[-1]}.mbtiles"
        shutil.copyfile(source or self.good, target)
        return target

    def broken(self, statement, parameters=()):
        path = self.copy()
        execute(path, statement, parameters)
        return path

    def set_meta(self, name, value):
        return self.broken("UPDATE metadata SET value = ? WHERE name = ?", (value, name))

    def assertFinding(self, report, code, severity):
        found = {f.code: f for f in report.findings}
        self.assertIn(code, found, f"findings were: {sorted(found)}")
        self.assertEqual(found[code].severity, severity)
        self.assertTrue(found[code].message and found[code].fix)

    def assertClean(self, report):
        self.assertEqual([(f.code, f.message) for f in report.findings], [])


class GoodFile(Base):
    def test_no_findings_alone(self):
        report = validate_mbtiles(self.good)
        self.assertClean(report)
        self.assertTrue(report.validated)
        self.assertEqual((report.errors, report.warnings), ([], []))

    def test_no_findings_against_its_georeference(self):
        self.assertClean(validate_mbtiles(self.good, georef=self.georef))

    def test_inspect_numbers_match_the_database(self):
        report = inspect_mbtiles(self.good)
        with MBTiles(self.good) as mb:
            stored = list(mb.iter_tiles())
        self.assertEqual(report.tile_count, len(stored))
        self.assertEqual(report.tile_bytes, sum(len(t[3]) for t in stored))
        self.assertEqual((report.min_zoom, report.max_zoom), (16, 18))
        self.assertEqual(report.file_bytes, self.good.stat().st_size)
        for stats in report.zooms:
            at_zoom = [t for t in stored if t[0] == stats.zoom]
            self.assertEqual(stats.tiles, len(at_zoom))
            self.assertEqual(stats.y_min, min(t[2] for t in at_zoom))
            self.assertEqual(stats.x_max, max(t[1] for t in at_zoom))
        biggest = max(len(t[3]) for t in stored)
        self.assertEqual(report.largest_tiles[0]["bytes"], biggest)
        west, south, east, north = report.tile_bounds
        self.assertTrue(west < -30 < east and south < -20 < north)
        self.assertFalse(report.validated)
        self.assertNotIn("findings", report.to_dict())


class Metadata(Base):
    def test_missing_required(self):
        report = validate_mbtiles(self.broken("DELETE FROM metadata WHERE name = 'name'"))
        self.assertFinding(report, "metadata-missing", "error")

    def test_missing_recommended(self):
        report = validate_mbtiles(self.broken("DELETE FROM metadata WHERE name = 'center'"))
        self.assertFinding(report, "metadata-incomplete", "warning")
        self.assertNotIn("metadata-missing", report.codes())

    def test_no_metadata_at_all(self):
        report = validate_mbtiles(self.broken("DELETE FROM metadata"))
        self.assertFinding(report, "metadata-missing", "error")
        self.assertFinding(report, "metadata-incomplete", "warning")

    def test_zoom_disagrees_with_tiles(self):
        report = validate_mbtiles(self.set_meta("maxzoom", "22"))
        self.assertFinding(report, "metadata-inconsistent", "warning")
        self.assertIn("maxzoom says 22", report.findings[0].message)

    def test_format_disagrees_with_tiles(self):
        report = validate_mbtiles(self.set_meta("format", "jpg"))
        self.assertFinding(report, "metadata-inconsistent", "error")

    def test_center_outside_bounds(self):
        report = validate_mbtiles(self.set_meta("center", "10,10,17"))
        self.assertFinding(report, "metadata-inconsistent", "warning")
        self.assertIn("center is outside bounds", report.findings[0].message)


class Bounds(Base):
    def bounds(self):
        with MBTiles(self.good) as mb:
            return parse_bounds(mb.metadata()["bounds"])

    def test_not_numbers(self):
        report = validate_mbtiles(self.set_meta("bounds", "west,south,east,north"))
        self.assertFinding(report, "bounds-invalid", "error")

    def test_out_of_range(self):
        report = validate_mbtiles(self.set_meta("bounds", "-30.1,-120.0,-29.9,-119.0"))
        self.assertFinding(report, "bounds-out-of-range", "error")

    def test_inverted(self):
        w, s, e, n = self.bounds()
        report = validate_mbtiles(self.set_meta("bounds", f"{e},{s},{w},{n}"))
        self.assertFinding(report, "bounds-inverted", "error")

    def test_latitude_first(self):
        w, s, e, n = self.bounds()
        report = validate_mbtiles(self.set_meta("bounds", f"{s},{w},{n},{e}"))
        self.assertFinding(report, "bounds-latlon-swapped", "error")
        self.assertEqual(len(report.errors), 1)

    def test_latitude_first_when_that_is_also_out_of_range(self):
        # A site at longitude 151 written latitude-first puts 151 in a
        # latitude slot. Use tiles from the other side of the world.
        path = self.dir / "far.mbtiles"
        with MBTiles(path, "w") as mb:
            mb.put_tile(12, *geo.lonlat_to_tile(151.0, -33.0, 12), png_bytes())
            mb.set_metadata({"name": "far", "format": "png", "type": "overlay",
                             "minzoom": 12, "maxzoom": 12, "center": "-33,151,12",
                             "bounds": "-33.05,150.95,-32.95,151.05"})
        report = validate_mbtiles(path)
        self.assertFinding(report, "bounds-latlon-swapped", "error")
        self.assertNotIn("bounds-out-of-range", report.codes())

    def test_somewhere_else(self):
        report = validate_mbtiles(self.set_meta("bounds", "10,10,10.01,10.01"))
        self.assertFinding(report, "bounds-mismatch", "error")

    def test_implausibly_large(self):
        report = validate_mbtiles(self.set_meta("bounds", "-40,-30,-20,-10"))
        self.assertFinding(report, "extent-implausible", "warning")
        self.assertNotIn("bounds-mismatch", report.codes())
        relaxed = validate_mbtiles(self.set_meta("bounds", "-40,-30,-20,-10"),
                                   max_extent_km=5000)
        self.assertNotIn("extent-implausible", relaxed.codes())

    def test_extent_helper(self):
        width, height = extent_km((-31, -21, -29, -19))
        self.assertAlmostEqual(width, 209.2, delta=0.5)
        self.assertAlmostEqual(height, 222.6, delta=0.5)


class RowOrder(Base):
    FLIP = "UPDATE tiles SET tile_row = (1 << zoom_level) - 1 - tile_row"

    def test_rows_stored_as_xyz(self):
        report = validate_mbtiles(self.broken(self.FLIP))
        self.assertFinding(report, "row-order-xyz", "error")
        self.assertNotIn("bounds-mismatch", report.codes())

    def test_rows_stored_as_xyz_without_bounds_needs_the_georeference(self):
        path = self.broken(self.FLIP)
        execute(path, "DELETE FROM metadata WHERE name = 'bounds'")
        self.assertNotIn("row-order-xyz", validate_mbtiles(path).codes())
        self.assertFinding(validate_mbtiles(path, georef=self.georef),
                           "row-order-xyz", "error")

    def test_wrong_georeference_for_this_file(self):
        path = self.broken("DELETE FROM metadata WHERE name = 'bounds'")
        elsewhere = GeoReference.from_box(WIDTH, HEIGHT, *box_around(WIDTH, HEIGHT, lon=40, lat=40))
        self.assertFinding(validate_mbtiles(path, georef=elsewhere), "bounds-mismatch", "error")


class Zooms(Base):
    def test_gap(self):
        report = validate_mbtiles(self.broken("DELETE FROM tiles WHERE zoom_level = 17"))
        self.assertFinding(report, "zoom-gap", "error")
        self.assertIn("17", report.findings[0].message)

    def test_dropping_an_end_zoom_is_not_a_gap(self):
        report = validate_mbtiles(self.broken("DELETE FROM tiles WHERE zoom_level = 16"))
        self.assertNotIn("zoom-gap", report.codes())
        self.assertFinding(report, "metadata-inconsistent", "warning")

    def test_no_tiles(self):
        report = validate_mbtiles(self.broken("DELETE FROM tiles"))
        self.assertFinding(report, "no-tiles", "error")

    def test_max_zoom_beyond_native_from_metadata(self):
        path = self.dir / "deep.mbtiles"
        tiler.build_mbtiles(marked_image(WIDTH, HEIGHT), self.georef, path, max_zoom=20)
        report = validate_mbtiles(path)
        self.assertFinding(report, "maxzoom-beyond-native", "warning")
        self.assertIn("16x more tiles", report.findings[0].message)
        self.assertEqual(report.errors, [])

    def test_max_zoom_beyond_native_from_georeference(self):
        path = self.dir / "deep2.mbtiles"
        tiler.build_mbtiles(marked_image(WIDTH, HEIGHT), self.georef, path, max_zoom=19)
        execute(path, "DELETE FROM metadata WHERE name LIKE 'overlay_%'")
        unknown = validate_mbtiles(path)
        self.assertFinding(unknown, "native-zoom-unknown", "info")
        self.assertNotIn("maxzoom-beyond-native", unknown.codes())
        self.assertFinding(validate_mbtiles(path, georef=self.georef),
                           "maxzoom-beyond-native", "warning")


class Tiles(Base):
    def test_wrong_tile_size(self):
        path = self.broken(
            "UPDATE tiles SET tile_data = ? WHERE rowid = (SELECT MIN(rowid) FROM tiles)",
            (png_bytes((512, 512)),))
        report = validate_mbtiles(path)
        self.assertFinding(report, "tile-size", "error")
        self.assertIn("512x512", report.findings[0].message)

    def test_unreadable_tile(self):
        path = self.broken(
            "UPDATE tiles SET tile_data = ? WHERE rowid = (SELECT MIN(rowid) FROM tiles)",
            (b"definitely not an image",))
        self.assertFinding(validate_mbtiles(path), "tile-unreadable", "error")

    def test_size_budget(self):
        over = validate_mbtiles(self.good, max_size_mb=0.001)
        self.assertFinding(over, "size-over-budget", "warning")
        self.assertNotIn("size-over-budget", validate_mbtiles(self.good, max_size_mb=1).codes())


class Rotation(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        box = box_around(WIDTH, HEIGHT)
        cls.truth = GeoReference.from_box(WIDTH, HEIGHT, *box, rotation=12.0)
        ignored = GeoReference.from_box(WIDTH, HEIGHT, *box, rotation=12.0, apply_rotation=False)
        cls.rotated = cls.dir / "rotated.mbtiles"
        cls.flat = cls.dir / "flat.mbtiles"
        tiler.build_mbtiles(marked_image(WIDTH, HEIGHT), cls.truth, cls.rotated)
        tiler.build_mbtiles(marked_image(WIDTH, HEIGHT), ignored, cls.flat)

    def strip(self, source):
        path = self.copy(source)
        execute(path, "DELETE FROM metadata WHERE name LIKE 'overlay_%'")
        return path

    def test_rotation_applied(self):
        self.assertClean(validate_mbtiles(self.rotated, georef=self.truth))

    def test_rotation_ignored(self):
        report = validate_mbtiles(self.flat, georef=self.truth)
        self.assertFinding(report, "rotation-ignored", "error")
        self.assertIn("12.00 degrees", report.errors[0].message)

    def test_rotation_ignored_is_invisible_without_the_georeference(self):
        self.assertClean(validate_mbtiles(self.flat))

    def test_rotation_ignored_measured_from_pixels(self):
        # A file from another tool has no overlay_rotation metadata.
        report = validate_mbtiles(self.strip(self.flat), georef=self.truth)
        self.assertFinding(report, "rotation-ignored", "error")

    def test_rotation_applied_measured_from_pixels(self):
        report = validate_mbtiles(self.strip(self.rotated), georef=self.truth)
        self.assertNotIn("rotation-ignored", report.codes())

    def test_opaque_extent_matches_the_footprint(self):
        with MBTiles(self.rotated) as mb:
            extent = opaque_extent_metres(mb, 18)
        for measured, expected in zip(extent, self.truth.bounds_metres()):
            self.assertAlmostEqual(measured, expected, delta=2 * geo.resolution(18))


class Georeference(Base):
    def test_lat_lon_swapped_box(self):
        w, s, e, n = box_around(WIDTH, HEIGHT)
        wrong = GeoReference.from_box(WIDTH, HEIGHT, s, w, n, e)
        path = self.dir / "swapped.mbtiles"
        tiler.build_mbtiles(marked_image(WIDTH, HEIGHT), wrong, path)
        report = validate_mbtiles(path, georef=wrong)
        self.assertFinding(report, "georef-latlon-swapped", "error")
        self.assertIn("longitude -30.00000, latitude -20.00000", report.errors[0].message)
        # The MBTiles is self-consistent, so nothing shows without the source.
        self.assertClean(validate_mbtiles(path))

    def test_lat_lon_swapped_corners(self):
        swapped = [(lat, lon) for lon, lat in self.georef.corners_lonlat()]
        wrong = GeoReference.from_corners_lonlat(WIDTH, HEIGHT, *swapped)
        report = validate_mbtiles(self.good, georef=wrong)
        self.assertFinding(report, "georef-latlon-swapped", "error")

    def test_distorted_but_not_swapped(self):
        w, s, e, n = box_around(WIDTH, HEIGHT)
        stretched = GeoReference.from_box(WIDTH, HEIGHT, w, s, e + (e - w), n)
        report = validate_mbtiles(self.good, georef=stretched)
        self.assertFinding(report, "georef-distorted", "warning")
        self.assertNotIn("georef-latlon-swapped", report.codes())

    def test_corners_that_no_affine_can_fit(self):
        tl, tr, br, bl = self.georef.corners_metres()
        bent = GeoReference.from_corners_metres(WIDTH, HEIGHT, tl, tr, (br[0] + 20, br[1] - 20), bl)
        report = validate_mbtiles(self.good, georef=bent)
        self.assertFinding(report, "georef-not-affine", "warning")

    def test_implausible_extent_in_the_georeference(self):
        huge = GeoReference.from_box(WIDTH, HEIGHT, -31.0, -20.75, -29.0, -19.25)
        report = validate_mbtiles(self.good, georef=huge)
        self.assertFinding(report, "extent-implausible", "warning")


class Formats(Base):
    def setUp(self):
        self.report = validate_mbtiles(
            self.broken("DELETE FROM tiles WHERE zoom_level = 17"), max_size_mb=0.001)

    def test_text(self):
        text = format_report(self.report, "text")
        self.assertIn("Validation report:", text)
        self.assertIn("[ERROR] zoom-gap:", text)
        self.assertIn("[WARNING] size-over-budget:", text)
        self.assertIn("Result: FAIL (1 error(s), 1 warning(s))", text)
        self.assertTrue(text.isascii())

    def test_json(self):
        data = json.loads(format_report(self.report, "json"))
        self.assertEqual(data["result"], "fail")
        self.assertEqual((data["error_count"], data["warning_count"]), (1, 1))
        self.assertEqual([f["code"] for f in data["findings"]], ["zoom-gap", "size-over-budget"])
        self.assertEqual([z["zoom"] for z in data["zooms"]], [16, 18])
        self.assertEqual(data["tile_count"], sum(z["tiles"] for z in data["zooms"]))

    def test_markdown(self):
        text = format_report(self.report, "markdown")
        self.assertIn("**Result: FAIL (1 error(s), 1 warning(s))**", text)
        self.assertIn("| error | `zoom-gap` |", text)
        self.assertIn("| Zoom | Tiles |", text)

    def test_passing_report(self):
        report = validate_mbtiles(self.good)
        self.assertIn("Result: PASS (0 error(s), 0 warning(s))", format_report(report, "text"))
        self.assertIn("No findings.", format_report(report, "markdown"))
        self.assertEqual(json.loads(format_report(report, "json"))["result"], "pass")

    def test_inspect_report_has_no_verdict(self):
        text = format_report(inspect_mbtiles(self.good), "text")
        self.assertIn("MBTiles report:", text)
        self.assertNotIn("Result:", text)
        with self.assertRaises(ValueError):
            format_report(self.report, "yaml")


if __name__ == "__main__":
    unittest.main()
