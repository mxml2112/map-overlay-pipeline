"""Tiling: a known coloured corner must land in the expected tile and pixel."""

import io
import tempfile
import unittest
from pathlib import Path

from helpers import BLUE, GREEN, LAT, LON, RED, marked_image, small_georef

from PIL import Image

from overlay import geo, sample, tiler
from overlay.georef import GeoReference, GeoreferenceError
from overlay.mbtiles import MBTiles

ZOOM = 18
TILE = geo.lonlat_to_tile(LON, LAT, ZOOM)
TRANSPARENT = (0, 0, 0, 0)


def aligned_georef(turns=0, offset=64, size=64, zoom=ZOOM):
    """A 64 px image placed 1:1 on tile pixels 64..128 of ``TILE``.

    ``turns`` rotates it counter-clockwise in quarter turns by listing the
    same four ground positions starting from a different corner.
    """
    b = geo.tile_bounds_metres(zoom, *TILE)
    res = geo.resolution(zoom)
    west, north = b.min_x + offset * res, b.max_y - offset * res
    east, south = west + size * res, north - size * res
    ring = [(west, north), (east, north), (east, south), (west, south)]
    # Counter-clockwise: the image's top-left goes to where bottom-left was.
    ring = ring[-turns:] + ring[:-turns] if turns else ring
    return GeoReference.from_corners_metres(size, size, *ring)


def render(georef, zoom=ZOOM, tile=TILE, image=None):
    pyramid = tiler.SourcePyramid(image or marked_image())
    return tiler.render_tile(pyramid, georef, zoom, *tile)


class AssertColour:
    def assertColour(self, tile, xy, expected, tolerance=3):
        actual = tile.getpixel(xy)
        expected = tuple(expected) + ((255,) if len(expected) == 3 else ())
        self.assertTrue(
            all(abs(a - e) <= tolerance for a, e in zip(actual, expected)),
            f"pixel {xy}: {actual} is not {expected}")


class Placement(AssertColour, unittest.TestCase):
    def test_corner_lands_on_the_expected_pixels(self):
        tile = render(aligned_georef())
        self.assertEqual(tile.size, (256, 256))
        self.assertEqual(tile.mode, "RGBA")
        # Red block: image pixels 0..15 -> tile pixels 64..79.
        self.assertColour(tile, (64, 64), RED)
        self.assertColour(tile, (78, 78), RED)
        self.assertColour(tile, (81, 81), BLUE)
        self.assertColour(tile, (81, 70), BLUE)
        # Green block in the opposite corner: tile pixels 112..127.
        self.assertColour(tile, (127, 127), GREEN)
        self.assertColour(tile, (110, 110), BLUE)

    def test_outside_the_image_is_transparent(self):
        tile = render(aligned_georef())
        for xy in ((63, 63), (63, 100), (100, 63), (128, 128), (128, 100), (0, 0), (255, 255)):
            self.assertEqual(tile.getpixel(xy), TRANSPARENT, xy)
        self.assertEqual(tile.getchannel("A").getbbox(), (64, 64, 128, 128))

    def test_neighbouring_tile_is_skipped(self):
        self.assertIsNone(render(aligned_georef(), tile=(TILE[0] + 1, TILE[1])))
        self.assertIsNone(render(aligned_georef(), tile=(TILE[0], TILE[1] - 1)))

    def test_image_split_across_tiles(self):
        # Shift the image so it straddles the right edge of the tile.
        georef = aligned_georef(offset=224)
        left = render(georef)
        right = render(georef, tile=(TILE[0] + 1, TILE[1] + 1))
        self.assertColour(left, (230, 230), RED)
        self.assertEqual(left.getchannel("A").getbbox(), (224, 224, 256, 256))
        self.assertEqual(right.getchannel("A").getbbox(), (0, 0, 32, 32))
        self.assertColour(right, (31, 31), GREEN)

    def test_quarter_turn_moves_the_red_corner_to_the_bottom_left(self):
        georef = aligned_georef(turns=1)
        self.assertAlmostEqual(georef.rotation_deg, 90.0, places=6)
        tile = render(georef)
        self.assertColour(tile, (70, 121), RED)      # bottom-left
        self.assertColour(tile, (70, 70), BLUE)      # where it used to be
        self.assertColour(tile, (121, 70), GREEN)    # green went to the top-right
        self.assertEqual(tile.getchannel("A").getbbox(), (64, 64, 128, 128))

    def test_half_turn_swaps_the_corners(self):
        tile = render(aligned_georef(turns=2))
        self.assertColour(tile, (121, 121), RED)
        self.assertColour(tile, (70, 70), GREEN)

    def test_rotation_from_a_box_matches_the_corner_form(self):
        # Same placement described as box + rotation instead of four corners.
        b = geo.tile_bounds_metres(ZOOM, *TILE)
        res = geo.resolution(ZOOM)
        west, south = geo.metres_to_lonlat(b.min_x + 64 * res, b.max_y - 128 * res)
        east, north = geo.metres_to_lonlat(b.min_x + 128 * res, b.max_y - 64 * res)
        georef = GeoReference.from_box(64, 64, west, south, east, north, rotation=90)
        tile = render(georef)
        self.assertColour(tile, (70, 121), RED)
        self.assertColour(tile, (121, 70), GREEN)

    def test_small_rotation_shifts_the_corner_down_and_left(self):
        b = geo.tile_bounds_metres(ZOOM, *TILE)
        res = geo.resolution(ZOOM)
        west, south = geo.metres_to_lonlat(b.min_x + 64 * res, b.max_y - 128 * res)
        east, north = geo.metres_to_lonlat(b.min_x + 128 * res, b.max_y - 64 * res)
        georef = GeoReference.from_box(64, 64, west, south, east, north, rotation=20)
        tile = render(georef)
        # Top-left corner (-32, -32) from the centre (96, 96), turned 20 deg
        # counter-clockwise on screen: x = 96 - 32cos - 32sin = 55.0,
        # y = 96 - 32cos + 32sin = 76.9.
        col, row = georef.metres_to_pixel(*geo.pixels_to_metres(
            TILE[0] * 256 + 55.0, TILE[1] * 256 + 76.9, ZOOM))
        self.assertAlmostEqual(col, 0.0, delta=0.1)
        self.assertAlmostEqual(row, 0.0, delta=0.1)
        self.assertColour(tile, (62, 80), RED)       # just inside that corner
        self.assertEqual(tile.getpixel((64, 64)), TRANSPARENT)  # vacated
        self.assertColour(tile, (96, 96), BLUE)      # the centre stays put

    def test_lower_zoom_uses_a_reduced_copy(self):
        # Two zooms up the same image is 16 px wide; colours must survive.
        georef = aligned_georef()
        zoom = ZOOM - 2
        tile_xy = (TILE[0] // 4, TILE[1] // 4)
        tile = render(georef, zoom=zoom, tile=tile_xy)
        x0, y0 = geo.metres_to_pixels(*georef.pixel_to_metres(0, 0), zoom)
        left, top = round(x0) - tile_xy[0] * 256, round(y0) - tile_xy[1] * 256
        self.assertEqual(tile.getchannel("A").getbbox(), (left, top, left + 16, top + 16))
        self.assertColour(tile, (left + 1, top + 1), RED, tolerance=8)
        self.assertColour(tile, (left + 8, top + 8), BLUE, tolerance=8)
        self.assertColour(tile, (left + 14, top + 14), GREEN, tolerance=8)

    def test_image_size_must_match_the_georeference(self):
        with self.assertRaisesRegex(GeoreferenceError, "64x64"):
            list(tiler.iter_tiles(marked_image(32, 32), aligned_georef(), ZOOM, ZOOM))


class ZoomSelection(unittest.TestCase):
    def test_native_zoom_of_the_sample(self):
        georef = sample.sample_georeference()
        # 0.25 m pixels at latitude -20 sit between zoom 19 (0.281 m) and 20.
        self.assertAlmostEqual(tiler.native_zoom_exact(georef), 19.166, places=2)
        self.assertEqual(tiler.native_zoom(georef), 19)
        self.assertEqual(tiler.default_zoom_range(georef), (14, 19))

    def test_one_to_one_image_is_native_at_its_zoom(self):
        self.assertEqual(tiler.native_zoom(aligned_georef()), ZOOM)

    def test_slightly_coarser_tiles_do_not_trigger_an_extra_zoom(self):
        # Source pixels 10% smaller than zoom-18 pixels: still zoom 18.
        b = geo.tile_bounds_metres(ZOOM, *TILE)
        size = 64 * geo.resolution(ZOOM) * 0.9
        georef = GeoReference.from_corners_metres(
            64, 64, (b.min_x, b.max_y), (b.min_x + size, b.max_y),
            (b.min_x + size, b.max_y - size), (b.min_x, b.max_y - size))
        self.assertEqual(tiler.native_zoom(georef), ZOOM)

    def test_min_zoom_keeps_the_overlay_visible(self):
        georef = aligned_georef()  # 64 px wide at zoom 18
        self.assertEqual(tiler.default_min_zoom(georef, ZOOM), ZOOM - 1)
        self.assertEqual(tiler.default_min_zoom(georef, ZOOM, min_pixels=8), ZOOM - 3)
        self.assertEqual(tiler.default_min_zoom(georef, 10), 10)


class Encoding(AssertColour, unittest.TestCase):
    def test_opaque_tile_drops_alpha_and_partial_tile_keeps_it(self):
        opaque = Image.new("RGBA", (256, 256), (9, 9, 9, 255))
        self.assertEqual(Image.open(io.BytesIO(tiler.encode_png(opaque))).mode, "RGB")
        partial = render(aligned_georef())
        self.assertEqual(Image.open(io.BytesIO(tiler.encode_png(partial))).mode, "RGBA")

    def test_palette_option_keeps_transparency(self):
        data = tiler.encode_png(render(aligned_georef()), colors=16)
        image = Image.open(io.BytesIO(data))
        self.assertEqual(image.mode, "P")
        rgba = image.convert("RGBA")
        self.assertEqual(rgba.getpixel((0, 0))[3], 0)
        self.assertColour(rgba, (70, 70), RED, tolerance=12)


class Build(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "out.mbtiles"

    def test_build_writes_the_pyramid_and_metadata(self):
        georef = small_georef(256, 192)
        result = tiler.build_mbtiles(marked_image(256, 192), georef, self.path, name="Test")
        self.assertEqual((result.min_zoom, result.max_zoom, result.native_zoom), (16, 18, 18))
        with MBTiles(self.path) as mb:
            self.assertEqual(mb.tile_count(), result.tiles_written)
            self.assertEqual([s["zoom"] for s in mb.zoom_stats()], [16, 17, 18])
            self.assertEqual({s["zoom"]: s["tiles"] for s in mb.zoom_stats()}, result.per_zoom)
            meta = mb.metadata()
        self.assertEqual(meta["name"], "Test")
        self.assertEqual(meta["format"], "png")
        self.assertEqual(meta["type"], "overlay")
        self.assertEqual((meta["minzoom"], meta["maxzoom"]), ("16", "18"))
        self.assertEqual(meta["overlay_native_zoom"], "18")
        self.assertEqual(meta["overlay_rotation"], "0")
        west, south, east, north = (float(v) for v in meta["bounds"].split(","))
        self.assertTrue(west < LON < east and south < LAT < north)
        self.assertEqual(meta["center"], "-30,-20,16")

    def test_rotated_build_skips_transparent_corner_tiles(self):
        georef = sample.sample_georeference()
        image = Image.new("RGB", (sample.WIDTH, sample.HEIGHT), BLUE)
        result = tiler.build_mbtiles(image, georef, self.path, min_zoom=18, max_zoom=18)
        cover = geo.tile_range(georef.bounds_metres(), 18).count
        self.assertGreater(result.tiles_skipped, 0)
        self.assertEqual(result.tiles_written + result.tiles_skipped, cover)

    def test_explicit_zoom_range_and_validation(self):
        georef = small_georef(256, 192)
        result = tiler.build_mbtiles(marked_image(256, 192), georef, self.path,
                                     min_zoom=17, max_zoom=17)
        self.assertEqual(list(result.per_zoom), [17])
        with self.assertRaisesRegex(ValueError, "zoom range"):
            tiler.build_mbtiles(marked_image(256, 192), georef, self.path,
                                min_zoom=18, max_zoom=12)


if __name__ == "__main__":
    unittest.main()
