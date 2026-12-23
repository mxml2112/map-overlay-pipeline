"""MBTiles read-back, the TMS row flip, and directory export/import."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from helpers import marked_image, png_bytes, small_georef

from overlay import geo, tiler
from overlay.mbtiles import (MBTiles, MBTilesError, export_directory,
                             format_number, import_directory)


class TempDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "t.mbtiles"

    def build(self, name="built.mbtiles"):
        path = self.dir / name
        tiler.build_mbtiles(marked_image(256, 192), small_georef(), path, name="Built")
        return path


class ReadWrite(TempDir):
    def test_schema_follows_the_spec(self):
        MBTiles(self.path, "w").close()
        with closing(sqlite3.connect(self.path)) as db:
            objects = dict(db.execute("SELECT name, type FROM sqlite_master"))
            columns = [row[1] for row in db.execute("PRAGMA table_info(tiles)")]
            unique = [row[2] for row in db.execute("PRAGMA index_list(tiles)")]
        self.assertEqual(objects["tiles"], "table")
        self.assertEqual(objects["metadata"], "table")
        self.assertEqual(objects["tile_index"], "index")
        self.assertEqual(columns, ["zoom_level", "tile_column", "tile_row", "tile_data"])
        self.assertEqual(unique, [1])

    def test_rows_are_stored_as_tms(self):
        data = png_bytes()
        with MBTiles(self.path, "w") as mb:
            mb.put_tile(10, 426, 570, data)
        with closing(sqlite3.connect(self.path)) as db:
            stored = db.execute(
                "SELECT zoom_level, tile_column, tile_row FROM tiles").fetchall()
        self.assertEqual(stored, [(10, 426, 1023 - 570)])

    def test_read_back(self):
        a, b = png_bytes(colour=(1, 2, 3, 255)), png_bytes(colour=(4, 5, 6, 255))
        with MBTiles(self.path, "w") as mb:
            mb.put_tile(3, 1, 0, a)
            mb.put_tile(3, 1, 7, b)
            mb.set_metadata({"name": "x", "minzoom": 3})
        with MBTiles(self.path) as mb:
            self.assertEqual(mb.get_tile(3, 1, 0), a)
            self.assertEqual(mb.get_tile(3, 1, 7), b)
            self.assertEqual(mb.get_tile_raw(3, 1, 7), a)  # XYZ row 0 is TMS row 7
            self.assertIsNone(mb.get_tile(3, 0, 0))
            self.assertEqual(mb.metadata(), {"name": "x", "minzoom": "3"})
            self.assertEqual(mb.tile_count(), 2)
            self.assertEqual(sorted(mb.tile_addresses(3)), [(1, 0), (1, 7)])
            self.assertEqual([(z, x, y) for z, x, y, _ in mb.iter_tiles()],
                             [(3, 1, 7), (3, 1, 0)])  # ordered by stored row

    def test_duplicate_address_replaces_the_tile(self):
        with MBTiles(self.path, "w") as mb:
            mb.put_tile(2, 1, 1, b"old")
            mb.put_tile(2, 1, 1, b"new")
            mb.set_metadata({"name": "a"})
            mb.set_metadata({"name": "b"})
        with MBTiles(self.path) as mb:
            self.assertEqual(mb.tile_count(), 1)
            self.assertEqual(mb.get_tile(2, 1, 1), b"new")
            self.assertEqual(mb.metadata()["name"], "b")

    def test_zoom_stats_and_largest(self):
        with MBTiles(self.path, "w") as mb:
            mb.put_tile(4, 2, 3, b"x" * 10)
            mb.put_tile(4, 3, 5, b"x" * 30)
            mb.put_tile(5, 0, 0, b"x" * 20)
        with MBTiles(self.path) as mb:
            stats = mb.zoom_stats()
            self.assertEqual([s["zoom"] for s in stats], [4, 5])
            self.assertEqual((stats[0]["tiles"], stats[0]["bytes"]), (2, 40))
            self.assertEqual((stats[0]["min_row"], stats[0]["max_row"]), (10, 12))
            self.assertEqual(mb.largest_tiles(2), [
                {"zoom": 4, "x": 3, "y": 5, "bytes": 30},
                {"zoom": 5, "x": 0, "y": 0, "bytes": 20}])

    def test_writing_replaces_an_existing_file(self):
        with MBTiles(self.path, "w") as mb:
            mb.put_tile(1, 0, 0, b"x")
        with MBTiles(self.path, "w"):
            pass
        with MBTiles(self.path) as mb:
            self.assertEqual(mb.tile_count(), 0)

    def test_errors(self):
        with self.assertRaisesRegex(MBTilesError, "not found"):
            MBTiles(self.dir / "missing.mbtiles")
        junk = self.dir / "junk.mbtiles"
        junk.write_bytes(b"this is not a database" * 100)
        with self.assertRaisesRegex(MBTilesError, "not a SQLite database"):
            MBTiles(junk)
        empty = self.dir / "empty.mbtiles"
        sqlite3.connect(empty).close()
        with self.assertRaisesRegex(MBTilesError, "no 'tiles' table"):
            MBTiles(empty)
        with self.assertRaises(ValueError):
            MBTiles(self.path, "a")

    def test_format_number(self):
        self.assertEqual(format_number(-30.0), "-30")
        self.assertEqual(format_number(-19.99813070001), "-19.9981307")
        self.assertEqual(format_number(0.0), "0")
        self.assertEqual(format_number(-0.00000001), "0")


class Directory(TempDir):
    def test_export_writes_xyz_tiles_and_metadata(self):
        source = self.build()
        out = self.dir / "site" / "tiles"
        count = export_directory(source, out)
        with MBTiles(source) as mb:
            tiles = list(mb.iter_tiles())
        self.assertEqual(count, len(tiles))
        for zoom, x, y, data in tiles:
            self.assertEqual((out / str(zoom) / str(x) / f"{y}.png").read_bytes(), data)
        info = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(info["name"], "Built")
        self.assertEqual((info["minzoom"], info["maxzoom"]), (16, 18))
        self.assertEqual(len(info["bounds"]), 4)
        self.assertEqual(len(info["footprint"]), 4)
        script = (out / "metadata.js").read_text(encoding="utf-8")
        self.assertTrue(script.startswith("window.OVERLAY_METADATA = {"))
        # The exported row is XYZ: the tile must contain the overlay centre.
        x, y = geo.lonlat_to_tile(-30.0, -20.0, 18)
        self.assertTrue((out / "18" / str(x) / f"{y}.png").is_file())

    def test_export_then_import_round_trip(self):
        source = self.build()
        out = self.dir / "tiles"
        export_directory(source, out)
        copy = self.dir / "copy.mbtiles"
        self.assertEqual(import_directory(out, copy), len(list(out.glob("*/*/*.png"))))
        with MBTiles(source) as a, MBTiles(copy) as b:
            self.assertEqual(list(a.iter_tiles()), list(b.iter_tiles()))
            original, restored = a.metadata(), b.metadata()
        for key in ("name", "format", "type", "bounds", "center", "minzoom",
                    "maxzoom", "overlay_footprint"):
            self.assertEqual(restored[key], original[key], key)

    def test_import_scheme_decides_the_row_flip(self):
        tiles = self.dir / "tiles" / "4" / "2"
        tiles.mkdir(parents=True)
        (tiles / "3.png").write_bytes(png_bytes())
        (tiles / "notes.txt").write_text("ignored")
        as_xyz, as_tms = self.dir / "xyz.mbtiles", self.dir / "tms.mbtiles"
        import_directory(self.dir / "tiles", as_xyz, scheme="xyz")
        import_directory(self.dir / "tiles", as_tms, scheme="tms")
        with MBTiles(as_xyz) as mb:
            self.assertEqual(mb.tile_addresses(4), [(2, 3)])
            self.assertIsNotNone(mb.get_tile_raw(4, 2, 12))
            meta = mb.metadata()
        with MBTiles(as_tms) as mb:
            self.assertIsNotNone(mb.get_tile_raw(4, 2, 3))
        self.assertEqual((meta["minzoom"], meta["maxzoom"], meta["format"]), ("4", "4", "png"))
        expected = geo.tile_bounds_lonlat(4, 2, 3)
        for value, wanted in zip(meta["bounds"].split(","), expected):
            self.assertAlmostEqual(float(value), wanted, places=6)

    def test_import_errors(self):
        with self.assertRaisesRegex(MBTilesError, "not a directory"):
            import_directory(self.dir / "nope", self.path)
        (self.dir / "empty").mkdir()
        with self.assertRaisesRegex(MBTilesError, "no tiles found"):
            import_directory(self.dir / "empty", self.path)
        with self.assertRaises(ValueError):
            import_directory(self.dir / "empty", self.path, scheme="zxy")


if __name__ == "__main__":
    unittest.main()
