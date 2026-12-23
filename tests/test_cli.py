"""The command line: full pipeline in a temporary folder, and exit codes."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import execute

from PIL import Image

from overlay import sample
from overlay.cli import main
from overlay.mbtiles import MBTiles

ROOT = Path(__file__).resolve().parent.parent


def run(*args):
    """Run the CLI in-process; returns ``(exit_code, stdout, stderr)``."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main([str(a) for a in args])
        except SystemExit as exc:  # argparse usage errors
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class Pipeline(unittest.TestCase):
    """sample -> build -> inspect -> validate -> export, as in the README."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._tmp.name)
        cls.image = cls.dir / "example_yard.png"
        cls.kml = cls.dir / "example_yard.kml"
        cls.sidecar = cls.dir / "example_yard.json"
        cls.mbtiles = cls.dir / "yard.mbtiles"
        cls.sample_result = run("sample", "--out", cls.dir,
                                "--thumbnail", cls.dir / "img" / "small.png")
        # Zooms 14-17 keep the test fast; the shipped example goes to 19.
        cls.build_result = run("build", cls.image, "--georef", cls.kml,
                               "-o", cls.mbtiles, "--max-zoom", 17, "--name", "Yard")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_sample_writes_plan_sidecar_and_kml(self):
        self.assertEqual(self.sample_result[0], 0)
        with Image.open(self.image) as image:
            self.assertEqual(image.size, (sample.WIDTH, sample.HEIGHT))
        with Image.open(self.dir / "img" / "small.png") as small:
            self.assertEqual(small.size, (1000, 700))
        self.assertIn("corners", json.loads(self.sidecar.read_text(encoding="utf-8")))
        self.assertIn("<rotation>8</rotation>", self.kml.read_text(encoding="utf-8"))

    def test_sample_plan_has_one_colour_per_corner(self):
        with Image.open(self.image) as image:
            corners = [image.getpixel(p) for p in ((8, 8), (1990, 8), (1990, 1390), (8, 1390))]
        self.assertEqual(len(set(corners)), 4)

    def test_build(self):
        code, out, _ = self.build_result
        self.assertEqual(code, 0)
        self.assertIn("zoom range    14-17 (native zoom 19)", out)
        self.assertIn("rotation 8.00 deg", out)
        with MBTiles(self.mbtiles) as mb:
            self.assertEqual(mb.metadata()["name"], "Yard")
            self.assertEqual([s["zoom"] for s in mb.zoom_stats()], [14, 15, 16, 17])

    def test_build_finds_the_sidecar_next_to_the_image(self):
        target = self.dir / "auto.mbtiles"
        code, out, _ = run("build", self.image, "-o", target, "--max-zoom", 15)
        self.assertEqual(code, 0)
        self.assertIn("example_yard.json", out)
        with MBTiles(target) as a, MBTiles(self.mbtiles) as b:
            # Sidecar and KML are equivalent, so the tiles are the same picture.
            self.assertEqual(sorted(a.tile_addresses(15)), sorted(b.tile_addresses(15)))

    def test_inspect_formats(self):
        code, text, _ = run("inspect", self.mbtiles)
        self.assertEqual(code, 0)
        self.assertIn("MBTiles report:", text)
        code, raw, _ = run("inspect", self.mbtiles, "--format", "json")
        data = json.loads(raw)
        with MBTiles(self.mbtiles) as mb:
            self.assertEqual(data["tile_count"], mb.tile_count())
        code, markdown, _ = run("inspect", self.mbtiles, "--format", "markdown")
        self.assertTrue(markdown.startswith("# MBTiles report:"))

    def test_report_to_file(self):
        target = self.dir / "reports" / "inspect.md"
        code, out, _ = run("inspect", self.mbtiles, "--format", "markdown", "-o", target)
        self.assertEqual(code, 0)
        self.assertTrue(target.read_text(encoding="utf-8").startswith("# MBTiles report:"))
        self.assertNotIn(b"\r\n", target.read_bytes())

    def test_validate_passes_with_exit_code_0(self):
        code, out, _ = run("validate", self.mbtiles, "--georef", self.kml)
        self.assertEqual(code, 0, out)
        self.assertIn("Result: PASS", out)
        code, _, _ = run("validate", self.mbtiles, "--georef", self.sidecar)
        self.assertEqual(code, 0)

    def test_validate_errors_give_exit_code_1(self):
        flat = self.dir / "flat.mbtiles"
        code, out, _ = run("build", self.image, "--georef", self.kml, "-o", flat,
                           "--max-zoom", 15, "--ignore-rotation")
        self.assertEqual(code, 0)
        self.assertIn("rotation of 8 deg in the georeference was ignored", out)
        code, raw, _ = run("validate", flat, "--georef", self.kml, "--format", "json")
        self.assertEqual(code, 1)
        data = json.loads(raw)
        self.assertEqual(data["result"], "fail")
        self.assertIn("rotation-ignored", [f["code"] for f in data["findings"]])

    def test_warnings_fail_only_with_strict(self):
        self.assertEqual(run("validate", self.mbtiles, "--max-size-mb", 0.001)[0], 0)
        self.assertEqual(run("validate", self.mbtiles, "--max-size-mb", 0.001, "--strict")[0], 1)

    def test_validate_reports_an_unusable_georeference(self):
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps({"size": [2000, 1400], "bounds": {
            "west": -20.0, "south": 150.9, "east": -19.9, "north": 151.0}}), encoding="utf-8")
        code, out, _ = run("validate", self.mbtiles, "--georef", bad)
        self.assertEqual(code, 1)
        self.assertIn("[ERROR] georef-invalid:", out)
        self.assertIn("order of the coordinates", out)

    def test_export_tiles_with_viewer(self):
        site = self.dir / "site"
        code, out, _ = run("export-tiles", self.mbtiles, site / "tiles", "--viewer")
        self.assertEqual(code, 0)
        with MBTiles(self.mbtiles) as mb:
            self.assertEqual(len(list((site / "tiles").glob("*/*/*.png"))), mb.tile_count())
        self.assertTrue((site / "tiles" / "metadata.js").is_file())
        html = (site / "index.html").read_text(encoding="utf-8")
        self.assertIn("tiles/{z}/{x}/{y}.png", html)
        self.assertIn("OpenStreetMap", html)
        self.assertIn("leaflet@1.9.4", html)

    def test_import_tiles_round_trip(self):
        tiles = self.dir / "roundtrip" / "tiles"
        self.assertEqual(run("export-tiles", self.mbtiles, tiles)[0], 0)
        copy = self.dir / "copy.mbtiles"
        self.assertEqual(run("import-tiles", tiles, copy)[0], 0)
        self.assertEqual(run("validate", copy, "--georef", self.kml)[0], 0)
        mirrored = self.dir / "mirrored.mbtiles"
        self.assertEqual(run("import-tiles", tiles, mirrored, "--scheme", "tms")[0], 0)
        code, out, _ = run("validate", mirrored)
        self.assertEqual(code, 1)
        self.assertIn("row-order-xyz", out)

    def test_contact_sheet(self):
        target = self.dir / "sheet.png"
        self.assertEqual(run("contact-sheet", self.mbtiles, target, "--zooms", 14, 16)[0], 0)
        with Image.open(target) as sheet:
            self.assertGreater(sheet.width, 800)

    def test_bad_input_gives_exit_code_2(self):
        code, _, err = run("inspect", self.dir / "missing.mbtiles")
        self.assertEqual(code, 2)
        self.assertIn("error: file not found", err)
        code, _, err = run("build", self.dir / "missing.png")
        self.assertEqual((code, "image not found" in err), (2, True))
        lonely = self.dir / "lonely.png"
        Image.new("RGB", (8, 8)).save(lonely)
        code, _, err = run("build", lonely)
        self.assertEqual((code, "no georeference given" in err), (2, True))
        code, _, err = run("build", lonely, "--georef", self.sidecar)
        self.assertEqual((code, "2000x1400" in err), (2, True))
        self.assertEqual(run("frobnicate")[0], 2)
        self.assertEqual(run()[0], 2)

    def test_python_dash_m_entry_point(self):
        done = subprocess.run(
            [sys.executable, "-m", "overlay", "validate", str(self.mbtiles), "--format", "json"],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["result"], "pass")
        broken = self.dir / "gap.mbtiles"
        broken.write_bytes(self.mbtiles.read_bytes())
        execute(broken, "DELETE FROM tiles WHERE zoom_level = 15")
        done = subprocess.run(
            [sys.executable, "-m", "overlay", "validate", str(broken)],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("zoom-gap", done.stdout)


if __name__ == "__main__":
    unittest.main()
