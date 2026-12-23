"""Reading a georeference from a JSON sidecar and from KML."""

import json
import math
import tempfile
import unittest
from pathlib import Path

from helpers import box_around, kml_text, marked_image

from overlay import geo, sample
from overlay.georef import (GeoReference, GeoreferenceError, find_georeference,
                            load_georeference, load_kml, load_sidecar)

BOX = box_around(400, 200)


def metres(box):
    return geo.lonlat_bounds_to_metres(geo.LonLatBounds(*box))


class AssertPoint:
    def assertPoint(self, actual, expected, places=4):
        self.assertAlmostEqual(actual[0], expected[0], places=places)
        self.assertAlmostEqual(actual[1], expected[1], places=places)


class Model(AssertPoint, unittest.TestCase):
    def test_box_without_rotation(self):
        g = GeoReference.from_box(400, 200, *BOX)
        m = metres(BOX)
        self.assertPoint(g.pixel_to_metres(0, 0), (m.min_x, m.max_y))
        self.assertPoint(g.pixel_to_metres(400, 200), (m.max_x, m.min_y))
        self.assertPoint(g.pixel_to_lonlat(200, 100), (-30.0, -20.0), places=8)
        self.assertAlmostEqual(g.rotation_deg, 0.0)
        self.assertFalse(g.is_mirrored)
        self.assertAlmostEqual(g.anisotropy, 1.0, places=6)
        self.assertAlmostEqual(g.ground_pixel_size, 0.5, places=6)
        self.assertAlmostEqual(g.corner_residual_m, 0.0, places=6)

    def test_inverse_mapping(self):
        g = GeoReference.from_box(400, 200, *BOX, rotation=33.0)
        for col, row in ((0, 0), (400, 0), (123.5, 77.25), (400, 200)):
            self.assertPoint(g.metres_to_pixel(*g.pixel_to_metres(col, row)), (col, row), 6)

    def test_rotation_is_counter_clockwise_about_the_centre(self):
        g = GeoReference.from_box(400, 200, *BOX, rotation=90.0)
        m = metres(BOX)
        cx, cy = (m.min_x + m.max_x) / 2, (m.min_y + m.max_y) / 2
        half_w, half_h = (m.max_x - m.min_x) / 2, (m.max_y - m.min_y) / 2
        # The top-left corner starts north-west of the centre; a quarter turn
        # counter-clockwise takes it to the south-west.
        self.assertPoint(g.pixel_to_metres(0, 0), (cx - half_h, cy - half_w))
        self.assertPoint(g.pixel_to_metres(400, 0), (cx - half_h, cy + half_w))
        self.assertPoint(g.center_metres(), (cx, cy))
        self.assertAlmostEqual(g.rotation_deg, 90.0, places=6)
        self.assertFalse(g.is_mirrored)

    def test_small_rotation_moves_the_top_left_corner_south_west(self):
        plain = GeoReference.from_box(400, 200, *BOX)
        turned = GeoReference.from_box(400, 200, *BOX, rotation=10.0)
        x0, y0 = plain.pixel_to_metres(0, 0)
        x1, y1 = turned.pixel_to_metres(0, 0)
        self.assertLess(y1, y0)
        self.assertLess(x1, x0)
        bigger, base = turned.bounds_metres(), plain.bounds_metres()
        self.assertGreater(bigger.max_y, base.max_y)
        for value, expected in zip(turned.unrotated_bounds_metres(), base):
            self.assertAlmostEqual(value, expected, places=4)

    def test_four_corners_equal_box_plus_rotation(self):
        box = GeoReference.from_box(400, 200, *BOX, rotation=-25.0)
        corners = GeoReference.from_corners_lonlat(400, 200, *box.corners_lonlat())
        for a, b in zip(corners.corners_metres(), box.corners_metres()):
            self.assertPoint(a, b, 5)
        self.assertAlmostEqual(corners.rotation_deg, -25.0, places=5)

    def test_corner_residual_reports_a_non_parallelogram(self):
        tl, tr, br, bl = GeoReference.from_box(400, 200, *BOX).corners_metres()
        bent = GeoReference.from_corners_metres(400, 200, tl, tr, (br[0] + 40, br[1]), bl)
        self.assertAlmostEqual(bent.corner_residual_m, 10.0, places=6)

    def test_swapped_reading_of_a_box(self):
        w, s, e, n = BOX
        wrong = GeoReference.from_box(400, 200, s, w, n, e)
        self.assertGreater(wrong.anisotropy, 1.05)
        fixed = wrong.with_lat_lon_swapped()
        self.assertAlmostEqual(fixed.anisotropy, 1.0, places=6)
        self.assertPoint(fixed.center_lonlat(), (-30.0, -20.0), 8)

    def test_swapped_corners_are_mirrored(self):
        good = GeoReference.from_box(400, 200, *BOX, rotation=8.0)
        swapped = [(lat, lon) for lon, lat in good.corners_lonlat()]
        wrong = GeoReference.from_corners_lonlat(400, 200, *swapped)
        self.assertTrue(wrong.is_mirrored)
        self.assertFalse(wrong.with_lat_lon_swapped().is_mirrored)

    def test_invalid_boxes(self):
        w, s, e, n = BOX
        with self.assertRaisesRegex(GeoreferenceError, "north"):
            GeoReference.from_box(400, 200, w, n, e, s)
        with self.assertRaisesRegex(GeoreferenceError, "east"):
            GeoReference.from_box(400, 200, e, s, w, n)
        with self.assertRaisesRegex(GeoreferenceError, "order of the coordinates"):
            GeoReference.from_box(400, 200, -20.0, 150.9, -19.9, 151.0)
        with self.assertRaisesRegex(GeoreferenceError, "Web Mercator"):
            GeoReference.from_box(400, 200, 10, 86, 11, 87)
        with self.assertRaisesRegex(GeoreferenceError, "rotation"):
            GeoReference.from_box(400, 200, w, s, e, n, rotation=270)


class Files(AssertPoint, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_sidecar_with_corners(self):
        expected = GeoReference.from_box(400, 200, *BOX, rotation=12.0)
        names = ("top_left", "top_right", "bottom_right", "bottom_left")
        path = self.write("plan.json", json.dumps({
            "size": [400, 200],
            "corners": dict(zip(names, expected.corners_lonlat()))}))
        g = load_georeference(path)
        self.assertEqual((g.width, g.height, g.source), (400, 200, "corners"))
        self.assertAlmostEqual(g.rotation_deg, 12.0, places=5)
        self.assertPoint(g.pixel_to_metres(0, 0), expected.pixel_to_metres(0, 0), 5)

    def test_sidecar_with_bounds_and_rotation(self):
        w, s, e, n = BOX
        path = self.write("plan.json", json.dumps({
            "size": [400, 200], "rotation": 30,
            "bounds": {"west": w, "south": s, "east": e, "north": n}}))
        g = load_sidecar(path)
        self.assertEqual(g.source, "box")
        self.assertAlmostEqual(g.rotation_deg, 30.0, places=6)
        flat = load_sidecar(path, apply_rotation=False)
        self.assertAlmostEqual(flat.rotation_deg, 0.0)
        self.assertEqual(flat.declared_rotation, 30.0)
        self.assertFalse(flat.rotation_applied)

    def test_sidecar_takes_the_size_from_the_image(self):
        marked_image(120, 80).save(self.dir / "plan.png")
        w, s, e, n = BOX
        path = self.write("plan.json", json.dumps({
            "image": "plan.png",
            "bounds": {"west": w, "south": s, "east": e, "north": n}}))
        g = load_sidecar(path)
        self.assertEqual((g.width, g.height), (120, 80))
        self.assertEqual(find_georeference(self.dir / "plan.png"), path)

    def test_sidecar_errors(self):
        with self.assertRaisesRegex(GeoreferenceError, "not valid JSON"):
            load_sidecar(self.write("a.json", "{nope"))
        with self.assertRaisesRegex(GeoreferenceError, "corners.*or.*bounds"):
            load_sidecar(self.write("b.json", '{"size": [4, 4]}'))
        with self.assertRaisesRegex(GeoreferenceError, "image size is unknown"):
            load_sidecar(self.write("c.json", '{"bounds": {}}'))
        with self.assertRaisesRegex(GeoreferenceError, "top_left"):
            load_sidecar(self.write("d.json", '{"size": [4, 4], "corners": {"top_left": [1]}}'))
        with self.assertRaisesRegex(GeoreferenceError, "west, south"):
            load_sidecar(self.write("e.json", '{"size": [4, 4], "bounds": {"west": 1}}'))

    def test_kml_without_rotation(self):
        g = load_georeference(self.write("plan.kml", kml_text(BOX)), image_size=(400, 200))
        m = metres(BOX)
        self.assertPoint(g.pixel_to_metres(0, 0), (m.min_x, m.max_y))
        self.assertAlmostEqual(g.rotation_deg, 0.0)
        self.assertEqual(g.declared_rotation, 0.0)
        self.assertTrue(g.rotation_applied)

    def test_kml_with_rotation(self):
        path = self.write("plan.kml", kml_text(BOX, rotation=8))
        g = load_kml(path, image_size=(400, 200))
        expected = GeoReference.from_box(400, 200, *BOX, rotation=8.0)
        self.assertAlmostEqual(g.rotation_deg, 8.0, places=6)
        for a, b in zip(g.corners_metres(), expected.corners_metres()):
            self.assertPoint(a, b)
        # The rotated footprint needs a larger bounding box than the LatLonBox.
        self.assertLess(g.bounds_lonlat().west, BOX[0])
        self.assertGreater(g.bounds_lonlat().north, BOX[3])

    def test_kml_rotation_can_be_ignored_but_is_remembered(self):
        path = self.write("plan.kml", kml_text(BOX, rotation=8))
        g = load_kml(path, image_size=(400, 200), apply_rotation=False)
        self.assertAlmostEqual(g.rotation_deg, 0.0)
        self.assertEqual(g.declared_rotation, 8.0)
        self.assertFalse(g.rotation_applied)

    def test_kml_without_namespace_and_size_from_icon(self):
        marked_image(120, 80).save(self.dir / "plan.png")
        g = load_kml(self.write("plan.kml", kml_text(BOX, namespace=False)))
        self.assertEqual((g.width, g.height), (120, 80))

    def test_kml_lat_lon_quad(self):
        expected = GeoReference.from_box(400, 200, *BOX, rotation=15.0)
        tl, tr, br, bl = expected.corners_lonlat()
        coordinates = " ".join(f"{lon!r},{lat!r},0" for lon, lat in (bl, br, tr, tl))
        path = self.write("quad.kml", f"""<kml xmlns="http://www.opengis.net/kml/2.2"
            xmlns:gx="urn:example:kml-extension"><GroundOverlay>
            <gx:LatLonQuad><coordinates>{coordinates}</coordinates></gx:LatLonQuad>
            </GroundOverlay></kml>""")
        g = load_kml(path, image_size=(400, 200))
        self.assertAlmostEqual(g.rotation_deg, 15.0, places=5)
        self.assertPoint(g.pixel_to_metres(0, 0), expected.pixel_to_metres(0, 0), 5)

    def test_kml_errors(self):
        with self.assertRaisesRegex(GeoreferenceError, "not valid XML"):
            load_kml(self.write("a.kml", "<kml><oops></kml>"), image_size=(4, 4))
        with self.assertRaisesRegex(GeoreferenceError, "no GroundOverlay"):
            load_kml(self.write("b.kml", "<kml><Placemark/></kml>"), image_size=(4, 4))
        with self.assertRaisesRegex(GeoreferenceError, "LatLonBox or LatLonQuad"):
            load_kml(self.write("c.kml", "<kml><GroundOverlay/></kml>"), image_size=(4, 4))
        broken = kml_text(BOX).replace("<north>", "<north>x")
        with self.assertRaisesRegex(GeoreferenceError, "<north> is not a number"):
            load_kml(self.write("d.kml", broken), image_size=(4, 4))

    def test_labels_come_from_the_file(self):
        from overlay.georef import read_labels
        kml = self.write("plan.kml", kml_text(BOX))
        self.assertEqual(read_labels(kml), ("test", ""))
        sidecar = self.write("plan.json", '{"name": "Yard", "description": "A plan"}')
        self.assertEqual(read_labels(sidecar), ("Yard", "A plan"))
        self.assertEqual(read_labels(self.write("bad.kml", "<kml>")), ("", ""))
        self.assertEqual(read_labels(self.dir / "missing.json"), ("", ""))

    def test_sidecar_size_must_match_the_image(self):
        w, s, e, n = BOX
        path = self.write("plan.json", json.dumps({
            "size": [400, 200],
            "bounds": {"west": w, "south": s, "east": e, "north": n}}))
        self.assertEqual(load_sidecar(path, image_size=(400, 200)).width, 400)
        with self.assertRaisesRegex(GeoreferenceError, "400x200 image but the image is 8x8"):
            load_sidecar(path, image_size=(8, 8))

    def test_loader_errors(self):
        with self.assertRaisesRegex(GeoreferenceError, "not found"):
            load_georeference(self.dir / "missing.kml")
        with self.assertRaisesRegex(GeoreferenceError, "unsupported"):
            load_georeference(self.write("plan.txt", "x"))
        self.assertIsNone(find_georeference(self.dir / "nothing.png"))


class Sample(AssertPoint, unittest.TestCase):
    def test_sidecar_and_kml_describe_the_same_placement(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "example_yard.json").write_text(sample.sidecar_text(), encoding="utf-8")
            Path(tmp, "example_yard.kml").write_text(sample.kml_text(), encoding="utf-8")
            from_json = load_georeference(Path(tmp, "example_yard.json"))
            from_kml = load_georeference(Path(tmp, "example_yard.kml"),
                                         image_size=(sample.WIDTH, sample.HEIGHT))
        for a, b in zip(from_json.corners_metres(), from_kml.corners_metres()):
            self.assertLess(math.hypot(a[0] - b[0], a[1] - b[1]), 0.01)
        self.assertAlmostEqual(from_json.rotation_deg, sample.ROTATION_DEG, places=3)
        self.assertAlmostEqual(from_kml.rotation_deg, sample.ROTATION_DEG, places=6)

    def test_sample_is_where_and_how_big_it_claims(self):
        g = sample.sample_georeference()
        self.assertPoint(g.center_lonlat(), (-30.0, -20.0), 6)
        self.assertAlmostEqual(g.ground_pixel_size, 0.25, places=5)
        self.assertAlmostEqual(g.anisotropy, 1.0, places=5)


if __name__ == "__main__":
    unittest.main()
