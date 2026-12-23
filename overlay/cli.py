"""Command line interface: ``python -m overlay <command>``.

Exit codes: 0 success, 1 ``validate`` found errors, 2 bad input or usage.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Optional, Sequence

from . import __version__
from .georef import (GeoreferenceError, find_georeference, load_georeference,
                     read_labels)
from .inspect import (DEFAULT_MAX_EXTENT_KM, DEFAULT_MAX_SIZE_MB, Finding,
                      format_report, inspect_mbtiles, validate_mbtiles)
from .mbtiles import MBTilesError, export_directory, import_directory

VIEWER = Path(__file__).parent / "viewer" / "index.html"


def _emit(text: str, output: Optional[str]) -> None:
    """Print a report, or write it to a file with LF line endings."""
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path.as_posix()}")
    else:
        sys.stdout.write(text)


def _image_size(image: Optional[str]):
    if not image:
        return None
    from PIL import Image
    with Image.open(image) as opened:
        return opened.size


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_sample(args) -> int:
    from .sample import write_sample
    for path in write_sample(args.out, thumbnail=args.thumbnail):
        print(f"wrote {path.as_posix()}")
    return 0


def cmd_build(args) -> int:
    from .tiler import build_mbtiles
    image = Path(args.image)
    if not image.is_file():
        raise GeoreferenceError(f"image not found: {image}")
    georef_path = Path(args.georef) if args.georef else find_georeference(image)
    if georef_path is None:
        raise GeoreferenceError(
            f"no georeference given and no {image.stem}.json or "
            f"{image.stem}.kml next to the image")
    georef = load_georeference(georef_path, image_size=_image_size(str(image)),
                               apply_rotation=not args.ignore_rotation)
    output = Path(args.output) if args.output else image.with_suffix(".mbtiles")
    name, description = read_labels(georef_path)
    result = build_mbtiles(
        image, georef, output,
        min_zoom=args.min_zoom, max_zoom=args.max_zoom,
        name=args.name or name or image.stem.replace("_", " ").title(),
        description=args.description or description,
        attribution=args.attribution, colors=args.colors)
    print(f"georeference  {georef_path.as_posix()} "
          f"(rotation {georef.rotation_deg:.2f} deg, "
          f"{georef.ground_pixel_size:.3f} m per source pixel)")
    if georef.declared_rotation and not georef.rotation_applied:
        print(f"warning       rotation of {georef.declared_rotation:g} deg "
              "in the georeference was ignored on request")
    print(f"zoom range    {result.min_zoom}-{result.max_zoom} "
          f"(native zoom {result.native_zoom})")
    print(f"tiles         {result.tiles_written} written, "
          f"{result.tiles_skipped} fully transparent skipped")
    for zoom in sorted(result.per_zoom):
        print(f"  zoom {zoom:<2}     {result.per_zoom[zoom]}")
    print(f"wrote {output.as_posix()} ({output.stat().st_size:,} bytes)")
    return 0


def cmd_export_tiles(args) -> int:
    out_dir = Path(args.out_dir)
    count = export_directory(args.mbtiles, out_dir)
    print(f"wrote {count} tiles and metadata to {out_dir.as_posix()}")
    if args.viewer:
        target = out_dir.parent / "index.html"
        shutil.copyfile(VIEWER, target)
        print(f"wrote {target.as_posix()}")
    return 0


def cmd_import_tiles(args) -> int:
    extra = {"name": args.name} if args.name else None
    count = import_directory(args.tiles_dir, args.mbtiles, args.scheme, extra)
    print(f"wrote {args.mbtiles} ({count} tiles, rows read as {args.scheme})")
    return 0


def cmd_inspect(args) -> int:
    _emit(format_report(inspect_mbtiles(args.mbtiles), args.format), args.output)
    return 0


def cmd_validate(args) -> int:
    georef, extra = None, []
    if args.georef:
        try:
            georef = load_georeference(args.georef, image_size=_image_size(args.image))
        except GeoreferenceError as exc:
            extra.append(Finding(
                "georef-invalid", "error",
                f"The georeference cannot be used: {exc}.",
                "Fix the coordinates; longitude comes first and both are in "
                "decimal degrees."))
    report = validate_mbtiles(
        args.mbtiles, georef=georef, max_size_mb=args.max_size_mb,
        max_extent_km=args.max_extent_km, extra_findings=extra)
    _emit(format_report(report, args.format), args.output)
    if report.errors or (args.strict and report.warnings):
        return 1
    return 0


def cmd_contact_sheet(args) -> int:
    from .preview import contact_sheet
    print(f"wrote {contact_sheet(args.mbtiles, args.output, args.zooms).as_posix()}")
    return 0


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m overlay",
        description="Turn a georeferenced site plan into map tiles (MBTiles) "
                    "and check the result.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def report_options(p):
        p.add_argument("--format", choices=("text", "json", "markdown"), default="text")
        p.add_argument("-o", "--output", help="write the report to a file")

    p = sub.add_parser("sample", help="draw the fictional Example Yard plan "
                                      "with its sidecar and KML")
    p.add_argument("--out", default="examples", help="output folder (default: examples)")
    p.add_argument("--thumbnail", help="also write a half-size copy of the plan here")
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("build", help="image + georeference -> MBTiles")
    p.add_argument("image")
    p.add_argument("--georef", help="JSON sidecar or KML (default: same name "
                                    "as the image, .json then .kml)")
    p.add_argument("-o", "--output", help="MBTiles to write (default: next to the image)")
    p.add_argument("--min-zoom", type=int, help="default: overlay still 32 px wide")
    p.add_argument("--max-zoom", type=int, help="default: native resolution of the image")
    p.add_argument("--name", help="name stored in the metadata (default: "
                                  "from the georeference, else the file name)")
    p.add_argument("--description", default="",
                   help="default: from the georeference")
    p.add_argument("--attribution", default="")
    p.add_argument("--colors", type=int, metavar="N",
                   help="palette PNG with N colours (smaller files)")
    p.add_argument("--ignore-rotation", action="store_true",
                   help="drop the rotation of the georeference (reproduces a "
                        "common mistake; used by the broken example)")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("export-tiles", help="MBTiles -> z/x/y.png folder (XYZ)")
    p.add_argument("mbtiles")
    p.add_argument("out_dir", help="folder for the tiles, for example docs/tiles")
    p.add_argument("--viewer", action="store_true",
                   help="also copy the static viewer next to the tiles folder")
    p.set_defaults(func=cmd_export_tiles)

    p = sub.add_parser("import-tiles", help="z/x/y.png folder -> MBTiles")
    p.add_argument("tiles_dir")
    p.add_argument("mbtiles")
    p.add_argument("--scheme", choices=("xyz", "tms"), default="xyz",
                   help="row numbering used by the folder (default: xyz)")
    p.add_argument("--name")
    p.set_defaults(func=cmd_import_tiles)

    p = sub.add_parser("inspect", help="describe an MBTiles file")
    p.add_argument("mbtiles")
    report_options(p)
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("validate", help="check an MBTiles file; exit 1 on errors")
    p.add_argument("mbtiles")
    p.add_argument("--georef", help="source georeference to compare with")
    p.add_argument("--image", help="source image (for its size)")
    p.add_argument("--max-size-mb", type=float, default=DEFAULT_MAX_SIZE_MB,
                   help=f"size budget (default: {DEFAULT_MAX_SIZE_MB:g})")
    p.add_argument("--max-extent-km", type=float, default=DEFAULT_MAX_EXTENT_KM,
                   help=f"largest plausible overlay (default: {DEFAULT_MAX_EXTENT_KM:g})")
    p.add_argument("--strict", action="store_true", help="warnings also fail")
    report_options(p)
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("contact-sheet", help="picture of the tiles at each zoom")
    p.add_argument("mbtiles")
    p.add_argument("output", help="PNG to write")
    p.add_argument("--zooms", type=int, nargs="+", help="zooms to show (default: all)")
    p.set_defaults(func=cmd_contact_sheet)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (GeoreferenceError, MBTilesError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
