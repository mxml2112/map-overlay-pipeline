"""Web Mercator maths against known values."""

import math
import unittest

from overlay import geo


class Constants(unittest.TestCase):
    def test_published_constants(self):
        self.assertAlmostEqual(geo.ORIGIN_SHIFT_M, 20037508.342789244, places=6)
        self.assertAlmostEqual(geo.INITIAL_RESOLUTION, 156543.03392804097, places=8)
        self.assertAlmostEqual(geo.MAX_LATITUDE, 85.0511287798066, places=10)


class DegreesAndMetres(unittest.TestCase):
    def test_origin(self):
        x, y = geo.lonlat_to_metres(0, 0)
        self.assertAlmostEqual(x, 0.0, places=9)
        self.assertAlmostEqual(y, 0.0, places=6)

    def test_edges_of_the_world_are_a_square(self):
        x, _ = geo.lonlat_to_metres(180, 0)
        _, y = geo.lonlat_to_metres(0, geo.MAX_LATITUDE)
        self.assertAlmostEqual(x, geo.ORIGIN_SHIFT_M, places=6)
        self.assertAlmostEqual(y, geo.ORIGIN_SHIFT_M, places=5)
        _, y_south = geo.lonlat_to_metres(0, -geo.MAX_LATITUDE)
        self.assertAlmostEqual(y_south, -geo.ORIGIN_SHIFT_M, places=5)

    def test_latitude_45_known_value(self):
        _, y = geo.lonlat_to_metres(0, 45)
        self.assertAlmostEqual(y, 5621521.486, places=2)

    def test_agrees_with_the_asinh_form(self):
        # y = R * asinh(tan(lat)) is an independent way to write the formula.
        for lat in (-80, -33.3, -20, 0.001, 12.5, 60, 84.9):
            _, y = geo.lonlat_to_metres(10, lat)
            expected = geo.EARTH_RADIUS_M * math.asinh(math.tan(math.radians(lat)))
            self.assertAlmostEqual(y, expected, places=5)

    def test_longitude_is_linear(self):
        x, _ = geo.lonlat_to_metres(-30, -20)
        self.assertAlmostEqual(x, -geo.ORIGIN_SHIFT_M / 6, places=6)

    def test_round_trip(self):
        for lon, lat in ((-30, -20), (0, 0), (179.999, 85), (-179.999, -85), (12.3456789, 45.6789)):
            back = geo.metres_to_lonlat(*geo.lonlat_to_metres(lon, lat))
            self.assertAlmostEqual(back[0], lon, places=9)
            self.assertAlmostEqual(back[1], lat, places=9)

    def test_rejects_positions_outside_the_projection(self):
        with self.assertRaises(ValueError):
            geo.lonlat_to_metres(0, 89)
        with self.assertRaises(ValueError):
            geo.lonlat_to_metres(181, 0)


class Resolution(unittest.TestCase):
    def test_halves_with_each_zoom(self):
        self.assertAlmostEqual(geo.resolution(0), 156543.03392804097, places=8)
        self.assertAlmostEqual(geo.resolution(1), 78271.51696402048, places=8)
        self.assertAlmostEqual(geo.resolution(19), 0.29858214173896974, places=12)

    def test_ground_resolution_shrinks_with_latitude(self):
        self.assertAlmostEqual(geo.ground_resolution(0, 10), geo.resolution(10))
        self.assertAlmostEqual(geo.ground_resolution(60, 10), geo.resolution(10) / 2)
        self.assertAlmostEqual(geo.ground_resolution(-20, 19), 0.28058, places=4)

    def test_zoom_for_resolution_inverts_resolution(self):
        for zoom in (0, 7, 19):
            self.assertAlmostEqual(geo.zoom_for_resolution(geo.resolution(zoom)), zoom)
        with self.assertRaises(ValueError):
            geo.zoom_for_resolution(0)


class PixelsAndTiles(unittest.TestCase):
    def test_origin_is_the_middle_of_the_zoom_0_tile(self):
        self.assertEqual(geo.metres_to_pixels(0, 0, 0), (128.0, 128.0))

    def test_pixel_origin_is_the_north_west_corner(self):
        px, py = geo.metres_to_pixels(-geo.ORIGIN_SHIFT_M, geo.ORIGIN_SHIFT_M, 3)
        self.assertAlmostEqual(px, 0.0)
        self.assertAlmostEqual(py, 0.0)

    def test_pixel_round_trip(self):
        x, y = geo.pixels_to_metres(*geo.metres_to_pixels(-3339584.7, -2273030.9, 17), 17)
        self.assertAlmostEqual(x, -3339584.7, places=6)
        self.assertAlmostEqual(y, -2273030.9, places=6)

    def test_known_tiles(self):
        self.assertEqual(geo.lonlat_to_tile(0, 0, 0), (0, 0))
        self.assertEqual(geo.lonlat_to_tile(0.0001, -0.0001, 1), (1, 1))
        self.assertEqual(geo.lonlat_to_tile(-0.0001, 0.0001, 1), (0, 0))
        self.assertEqual(geo.lonlat_to_tile(-180, 85, 3), (0, 0))
        self.assertEqual(geo.lonlat_to_tile(179.9, -85, 3), (7, 7))
        # x: (180 - 30) / 360 * 1024 = 426.67; y from the Mercator formula.
        self.assertEqual(geo.lonlat_to_tile(-30, -20, 10), (426, 570))
        self.assertEqual(geo.lonlat_to_tile(-30, -20, 19), (218453, 291881))

    def test_tile_index_is_clamped_at_the_edge(self):
        self.assertEqual(geo.lonlat_to_tile(180, -geo.MAX_LATITUDE, 2), (3, 3))

    def test_tile_bounds(self):
        world = geo.tile_bounds_metres(0, 0, 0)
        for value, expected in zip(world, (-1, -1, 1, 1)):
            self.assertAlmostEqual(value, expected * geo.ORIGIN_SHIFT_M, places=6)
        west, south, east, north = geo.tile_bounds_lonlat(1, 0, 0)
        self.assertAlmostEqual(west, -180)
        self.assertAlmostEqual(south, 0)
        self.assertAlmostEqual(east, 0)
        self.assertAlmostEqual(north, geo.MAX_LATITUDE)

    def test_neighbouring_tiles_share_an_edge(self):
        a = geo.tile_bounds_metres(12, 1705, 2283)
        right = geo.tile_bounds_metres(12, 1706, 2283)
        below = geo.tile_bounds_metres(12, 1705, 2284)
        self.assertAlmostEqual(a.max_x, right.min_x, places=6)
        self.assertAlmostEqual(a.min_y, below.max_y, places=6)

    def test_point_is_inside_its_tile(self):
        x, y = geo.lonlat_to_metres(-30, -20)
        for zoom in range(0, 22):
            b = geo.tile_bounds_metres(zoom, *geo.metres_to_tile(x, y, zoom))
            self.assertTrue(b.min_x <= x < b.max_x and b.min_y < y <= b.max_y, zoom)


class RowFlip(unittest.TestCase):
    def test_xyz_to_tms(self):
        self.assertEqual(geo.flip_row(0, 0), 0)
        self.assertEqual(geo.flip_row(1, 0), 1)
        self.assertEqual(geo.flip_row(3, 0), 7)
        self.assertEqual(geo.flip_row(10, 570), 453)

    def test_is_its_own_inverse(self):
        for zoom, row in ((5, 3), (19, 291881), (22, 0)):
            self.assertEqual(geo.flip_row(zoom, geo.flip_row(zoom, row)), row)


class Cover(unittest.TestCase):
    def test_a_tile_covers_exactly_itself(self):
        bounds = geo.tile_bounds_metres(14, 6826, 9121)
        self.assertEqual(geo.tile_range(bounds, 14), geo.TileRange(6826, 9121, 6826, 9121))

    def test_box_spanning_several_tiles(self):
        a = geo.tile_bounds_metres(16, 27306, 36484)
        b = geo.tile_bounds_metres(16, 27307, 36486)
        inset = 5.0
        box = geo.MetreBounds(a.min_x + inset, b.min_y + inset, b.max_x - inset, a.max_y - inset)
        tiles = list(geo.tiles_covering(box, 16))
        self.assertEqual(geo.tile_range(box, 16).count, 6)
        self.assertEqual(tiles, [(27306, 36484), (27307, 36484), (27306, 36485),
                                 (27307, 36485), (27306, 36486), (27307, 36486)])

    def test_cover_quadruples_inside_one_parent(self):
        parent = geo.tile_bounds_metres(10, 426, 570)
        self.assertEqual(geo.tile_range(parent, 11), geo.TileRange(852, 1140, 853, 1141))
        self.assertEqual(geo.tile_range(parent, 12).count, 16)

    def test_bounds_conversion_round_trip(self):
        box = geo.LonLatBounds(-30.01, -20.01, -29.99, -19.99)
        back = geo.metre_bounds_to_lonlat(geo.lonlat_bounds_to_metres(box))
        for value, expected in zip(back, box):
            self.assertAlmostEqual(value, expected, places=9)


if __name__ == "__main__":
    unittest.main()
