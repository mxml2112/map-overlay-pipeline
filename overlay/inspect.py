"""``inspect`` and ``validate`` reports for any MBTiles file.

``inspect`` describes what is in the file. ``validate`` adds *findings*:
the usual reasons an overlay shows up in the wrong place, rotated, blurry or
too heavy for a phone. Each finding has a stable code, a severity
(``error``, ``warning`` or ``info``), a message and a suggested fix.

Checks that only need the MBTiles always run. Checks that compare the tiles
with their source (rotation, coordinate order, native resolution) run when
the original georeference is supplied.
"""

from __future__ import annotations

import io
import json
import math
import struct
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from . import geo
from .georef import GeoReference
from .mbtiles import MBTiles, format_number
from .tiler import native_zoom

SEVERITIES = ("error", "warning", "info")
REQUIRED_METADATA = ("name", "format")
RECOMMENDED_METADATA = ("bounds", "center", "minzoom", "maxzoom", "type")
DEFAULT_MAX_SIZE_MB = 25.0
DEFAULT_MAX_EXTENT_KM = 100.0
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass
class Finding:
    code: str
    severity: str
    message: str
    fix: str = ""


@dataclass
class ZoomStats:
    zoom: int
    tiles: int
    bytes: int
    x_min: int
    x_max: int
    y_min: int  # XYZ rows, assuming the file stores TMS as the spec says
    y_max: int
    ground_resolution_m: float


@dataclass
class Report:
    path: str
    file_bytes: int
    metadata: dict
    zooms: list[ZoomStats]
    tile_count: int
    tile_bytes: int
    #: Box covered by the tiles of the deepest zoom, in degrees.
    tile_bounds: Optional[tuple[float, float, float, float]]
    largest_tiles: list[dict]
    findings: list[Finding] = field(default_factory=list)
    validated: bool = False

    @property
    def min_zoom(self) -> Optional[int]:
        return self.zooms[0].zoom if self.zooms else None

    @property
    def max_zoom(self) -> Optional[int]:
        return self.zooms[-1].zoom if self.zooms else None

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    def codes(self) -> set[str]:
        return {f.code for f in self.findings}

    def to_dict(self) -> dict:
        data = asdict(self)
        data["min_zoom"], data["max_zoom"] = self.min_zoom, self.max_zoom
        if self.validated:
            data["result"] = "fail" if self.errors else "pass"
            data["error_count"] = len(self.errors)
            data["warning_count"] = len(self.warnings)
        else:
            del data["findings"]
        del data["validated"]
        return data


# --------------------------------------------------------------------------
# inspect
# --------------------------------------------------------------------------

def _coverage(stats: "ZoomStats", tms: bool = True) -> geo.LonLatBounds:
    """Box covered by one zoom's tiles.

    ``tms=True`` trusts the file (rows stored bottom-up, as the spec says).
    ``tms=False`` answers "where would these tiles be if the rows had been
    stored top-down by mistake?".
    """
    zoom, rows = stats.zoom, (stats.y_min, stats.y_max)
    if not tms:
        rows = (geo.flip_row(zoom, rows[1]), geo.flip_row(zoom, rows[0]))
    top = geo.tile_bounds_lonlat(zoom, stats.x_min, rows[0])
    bottom = geo.tile_bounds_lonlat(zoom, stats.x_max, rows[1])
    return geo.LonLatBounds(top.west, bottom.south, bottom.east, top.north)


def inspect_mbtiles(path, largest: int = 5) -> Report:
    """Describe an MBTiles file without judging it."""
    path = Path(path)
    with MBTiles(path) as source:
        metadata = source.metadata()
        raw = source.zoom_stats()
        largest_tiles = source.largest_tiles(largest)
    zooms = []
    for stats in raw:
        zoom = stats["zoom"]
        entry = ZoomStats(
            zoom=zoom, tiles=stats["tiles"], bytes=stats["bytes"],
            x_min=stats["min_column"], x_max=stats["max_column"],
            y_min=geo.flip_row(zoom, stats["max_row"]),
            y_max=geo.flip_row(zoom, stats["min_row"]),
            ground_resolution_m=0.0,
        )
        cover = _coverage(entry)
        entry.ground_resolution_m = round(
            geo.ground_resolution((cover.south + cover.north) / 2, zoom), 4)
        zooms.append(entry)
    tile_bounds = None
    if zooms:
        tile_bounds = tuple(round(v, 7) for v in _coverage(zooms[-1]))
    return Report(
        path=str(path).replace("\\", "/"),
        file_bytes=path.stat().st_size,
        metadata=metadata,
        zooms=zooms,
        tile_count=sum(z.tiles for z in zooms),
        tile_bytes=sum(z.bytes for z in zooms),
        tile_bounds=tile_bounds,
        largest_tiles=largest_tiles,
    )


# --------------------------------------------------------------------------
# small geometry helpers
# --------------------------------------------------------------------------

def parse_bounds(text: str) -> Optional[tuple[float, float, float, float]]:
    """``"west,south,east,north"`` to four floats, or ``None``."""
    try:
        values = tuple(float(v) for v in text.split(","))
    except (AttributeError, ValueError):
        return None
    if len(values) != 4 or not all(math.isfinite(v) for v in values):
        return None
    return values


def _in_range(b) -> bool:
    west, south, east, north = b
    return (-180 <= west <= 180 and -180 <= east <= 180
            and -90 <= south <= 90 and -90 <= north <= 90)


def _ordered(b) -> bool:
    return b[0] < b[2] and b[1] < b[3]


def _intersects(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def extent_km(b) -> tuple[float, float]:
    """Approximate width and height of a box in degrees, in kilometres."""
    west, south, east, north = b
    mid = math.radians((south + north) / 2)
    width = math.radians(east - west) * math.cos(mid) * geo.EARTH_RADIUS_M / 1000
    height = math.radians(north - south) * geo.EARTH_RADIUS_M / 1000
    return abs(width), abs(height)


def _fmt_bounds(b) -> str:
    return "W {:.6f}  S {:.6f}  E {:.6f}  N {:.6f}".format(*b)


# --------------------------------------------------------------------------
# checks that need only the MBTiles
# --------------------------------------------------------------------------

def check_metadata(report: Report, sample_format: Optional[str]) -> list[Finding]:
    findings = []
    meta = report.metadata
    missing = [k for k in REQUIRED_METADATA if not meta.get(k)]
    if missing:
        findings.append(Finding(
            "metadata-missing", "error",
            f"Required metadata is missing: {', '.join(missing)}.",
            "Write name and format (png, jpg or webp) to the metadata table."))
    absent = [k for k in RECOMMENDED_METADATA if not meta.get(k)]
    if absent:
        findings.append(Finding(
            "metadata-incomplete", "warning",
            f"Recommended metadata is missing: {', '.join(absent)}. Clients "
            "use it to find the overlay and to know which zooms to request.",
            "Add bounds, center, minzoom, maxzoom and type=overlay."))

    problems = []
    for key, actual in (("minzoom", report.min_zoom), ("maxzoom", report.max_zoom)):
        if meta.get(key) and actual is not None:
            try:
                declared = int(meta[key])
            except ValueError:
                problems.append(f"{key} is not an integer ({meta[key]!r})")
                continue
            if declared != actual:
                problems.append(f"{key} says {declared} but the tiles "
                                f"{'start' if key == 'minzoom' else 'stop'} at {actual}")
    declared_format = meta.get("format", "").lower().replace("jpeg", "jpg")
    severity = "warning"
    if declared_format and sample_format and declared_format != sample_format:
        problems.append(f"format says {declared_format} but the tiles are {sample_format}")
        severity = "error"
    bounds = parse_bounds(meta.get("bounds", ""))
    if meta.get("center"):
        try:
            lon, lat, zoom = (float(v) for v in meta["center"].split(","))
            if bounds and _ordered(bounds) and not (
                    bounds[0] <= lon <= bounds[2] and bounds[1] <= lat <= bounds[3]):
                problems.append("center is outside bounds")
            if report.zooms and not report.min_zoom <= zoom <= report.max_zoom:
                problems.append(f"center zoom {zoom:g} is outside the zoom range")
        except ValueError:
            problems.append(f"center is not 'lon,lat,zoom' ({meta['center']!r})")
    if problems:
        findings.append(Finding(
            "metadata-inconsistent", severity,
            "Metadata disagrees with the tiles: " + "; ".join(problems) + ".",
            "Rewrite the metadata from the tiles actually stored."))
    return findings


def check_bounds(report: Report, reference: Optional[tuple] = None) -> list[Finding]:
    """Metadata bounds: valid, ordered, and where the tiles are.

    ``reference`` is an independent idea of where the overlay should be (the
    footprint of the source georeference). It lets the row-order check run
    even when the metadata has no bounds.
    """
    findings = []
    text = report.metadata.get("bounds")
    bounds = parse_bounds(text) if text else None
    if text and bounds is None:
        return [Finding(
            "bounds-invalid", "error",
            f"The bounds metadata is not four numbers: {text!r}.",
            "Write bounds as west,south,east,north in degrees.")]
    if not report.zooms:
        return findings
    cover = _coverage(report.zooms[-1], tms=True)
    cover_xyz = _coverage(report.zooms[-1], tms=False)

    expected = bounds if bounds is not None else reference
    if expected is None:
        return findings
    sane = _in_range(expected) and _ordered(expected)
    if sane and _intersects(expected, cover):
        return findings

    if bounds is not None:
        swapped = (bounds[1], bounds[0], bounds[3], bounds[2])
        if _in_range(swapped) and _ordered(swapped) and _intersects(swapped, cover):
            return [Finding(
                "bounds-latlon-swapped", "error",
                f"The bounds metadata ({text}) only matches the tiles when "
                "read as south,west,north,east: latitude and longitude are "
                "in the wrong order.",
                "Write bounds as west,south,east,north (longitude first).")]
    if sane and _intersects(expected, cover_xyz):
        return [Finding(
            "row-order-xyz", "error",
            "The tiles sit where the overlay should be only if tile_row is "
            "read as XYZ. MBTiles rows are TMS (row 0 in the south), so "
            "clients will draw this overlay mirrored across the equator.",
            "Flip the rows on import: tile_row = 2^zoom - 1 - y.")]
    if bounds is None:
        return [Finding(
            "bounds-mismatch", "error",
            "The tiles are not where the source georeference puts the "
            f"overlay. Tiles cover {_fmt_bounds(cover)}.",
            "Rebuild the tiles from the georeference, or check that this is "
            "the right georeference for this file.")]
    if not _in_range(bounds):
        findings.append(Finding(
            "bounds-out-of-range", "error",
            f"The bounds metadata ({text}) is outside the valid range "
            "(longitude -180..180, latitude -90..90).",
            "Check the coordinate order and units; bounds are "
            "west,south,east,north in decimal degrees."))
    elif not _ordered(bounds):
        findings.append(Finding(
            "bounds-inverted", "error",
            f"The bounds metadata ({text}) has west >= east or south >= north.",
            "Write the smaller longitude and latitude first: "
            "west,south,east,north."))
    else:
        findings.append(Finding(
            "bounds-mismatch", "error",
            f"The bounds metadata ({text}) does not overlap the tiles, which "
            f"cover {_fmt_bounds(cover)}.",
            "Recompute bounds from the georeference used to build the tiles."))
    return findings


def check_extent(report: Report, max_extent_km: float) -> list[Finding]:
    bounds = parse_bounds(report.metadata.get("bounds", ""))
    if bounds is None or not (_in_range(bounds) and _ordered(bounds)):
        bounds = report.tile_bounds
        # Tile coverage is rounded outwards to whole tiles, so it only
        # counts when it is far beyond the limit.
        slack = 2.0
    else:
        slack = 1.0
    if bounds is None:
        return []
    width, height = extent_km(bounds)
    if max(width, height) <= max_extent_km * slack:
        return []
    return [Finding(
        "extent-implausible", "warning",
        f"The overlay spans about {width:,.0f} km by {height:,.0f} km, more "
        f"than the {max_extent_km:g} km expected for a site plan.",
        "Look for a misplaced decimal point, minutes read as decimals, or "
        "metres entered as degrees in the corner coordinates.")]


def check_zooms(report: Report) -> list[Finding]:
    present = {z.zoom for z in report.zooms}
    if not present:
        return []
    missing = [z for z in range(min(present), max(present) + 1) if z not in present]
    if not missing:
        return []
    return [Finding(
        "zoom-gap", "error",
        f"Zoom levels {', '.join(map(str, missing))} are missing between "
        f"{min(present)} and {max(present)}; the overlay disappears or "
        "turns blurry while zooming through them.",
        "Render every zoom in the range.")]


def sniff_format(head: bytes) -> Optional[str]:
    if head.startswith(PNG_MAGIC):
        return "png"
    if head.startswith(b"\xff\xd8"):
        return "jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def check_tile_images(source: MBTiles) -> tuple[list[Finding], Optional[str]]:
    """Every tile must be a readable 256 x 256 image.

    PNG sizes are read from the header (no decoding); other formats are
    opened with Pillow.
    """
    wrong, unreadable, first_format = [], [], None
    for zoom, column, row, head in source.tile_headers():
        kind = sniff_format(head)
        first_format = first_format or kind
        address = f"{zoom}/{column}/{geo.flip_row(zoom, row)}"
        if kind == "png" and len(head) >= 24:
            size = struct.unpack(">II", head[16:24])
        else:
            try:
                from PIL import Image
                with Image.open(io.BytesIO(source.get_tile_raw(zoom, column, row))) as im:
                    size = im.size
            except Exception:
                unreadable.append(address)
                continue
        if size != (geo.TILE_SIZE, geo.TILE_SIZE):
            wrong.append(f"{address} is {size[0]}x{size[1]}")
    findings = []
    if unreadable:
        findings.append(Finding(
            "tile-unreadable", "error",
            f"{len(unreadable)} tile(s) are not readable images, for "
            f"example {unreadable[0]}.",
            "Re-export the tiles; the blobs are truncated or not images."))
    if wrong:
        findings.append(Finding(
            "tile-size", "error",
            f"{len(wrong)} tile(s) are not 256x256, for example {wrong[0]}. "
            "Clients place tiles on a 256 px grid, so other sizes are "
            "squeezed or drawn at the wrong scale.",
            "Render 256x256 tiles (or declare the real tile size to a "
            "client that supports it)."))
    return findings, first_format


def check_size(report: Report, max_size_mb: float) -> list[Finding]:
    size_mb = report.file_bytes / 1e6
    if size_mb <= max_size_mb:
        return []
    deepest = report.zooms[-1] if report.zooms else None
    share = f" Zoom {deepest.zoom} alone holds {deepest.bytes / 1e6:.1f} MB." if deepest else ""
    return [Finding(
        "size-over-budget", "warning",
        f"The file is {size_mb:.2f} MB, over the {max_size_mb:g} MB budget "
        f"for syncing to a phone.{share}",
        "Drop the deepest zoom, reduce the colours (--colors), or split the "
        "site into smaller overlays.")]


def check_native_zoom(report: Report, georef: Optional[GeoReference]) -> list[Finding]:
    native = None
    if georef is not None:
        native = native_zoom(georef)
    else:
        try:
            native = int(report.metadata["overlay_native_zoom"])
        except (KeyError, ValueError):
            pass
    if native is None or report.max_zoom is None:
        if report.max_zoom is None:
            return []
        return [Finding(
            "native-zoom-unknown", "info",
            "The native resolution of the source is unknown, so the max "
            "zoom could not be checked.",
            "Pass --georef (and --image) to compare with the source.")]
    if report.max_zoom <= native:
        return []
    extra = report.max_zoom - native
    return [Finding(
        "maxzoom-beyond-native", "warning",
        f"Max zoom is {report.max_zoom} but the source image only has "
        f"detail up to zoom {native}. The {extra} extra level(s) enlarge "
        f"existing pixels by {2 ** extra}x: blurry on screen and about "
        f"{4 ** extra}x more tiles to store and sync.",
        f"Rebuild with --max-zoom {native} and let the map client overzoom.")]


# --------------------------------------------------------------------------
# checks that compare with the source georeference
# --------------------------------------------------------------------------

def check_georeference(georef: GeoReference, max_extent_km: float) -> list[Finding]:
    """Is the georeference itself plausible?"""
    findings = []
    if georef.is_mirrored or georef.anisotropy > 1.05:
        swapped = georef.with_lat_lon_swapped()
        what = ("mirrors the image" if georef.is_mirrored else
                f"stretches the pixels {georef.anisotropy:.2f}x in one direction")
        if swapped and not swapped.is_mirrored and swapped.anisotropy < 1.02:
            lon, lat = swapped.center_lonlat()
            findings.append(Finding(
                "georef-latlon-swapped", "error",
                f"The georeference {what}, and reading the coordinates in "
                "the opposite order gives an undistorted image centred on "
                f"longitude {lon:.5f}, latitude {lat:.5f}. Latitude and "
                "longitude are swapped, so the overlay is drawn in the "
                "wrong place.",
                "Swap the coordinates: longitude is x (west/east), latitude "
                "is y (south/north)."))
        else:
            findings.append(Finding(
                "georef-distorted", "warning",
                f"The georeference {what}. A plan drawn to scale should map "
                "to square, unmirrored pixels.",
                "Check each corner coordinate against the drawing."))
    px = min(georef.pixel_size)
    if georef.corner_residual_m > 2 * px:
        findings.append(Finding(
            "georef-not-affine", "warning",
            f"The four corners are {georef.corner_residual_m / px:.1f} px "
            "away from a parallelogram; an affine mapping cannot fit them "
            "exactly.",
            "Check the corners, or warp the image with a tool that supports "
            "projective transforms."))
    width, height = extent_km(georef.bounds_lonlat())
    if max(width, height) > max_extent_km:
        findings.append(Finding(
            "extent-implausible", "warning",
            f"The georeference spans about {width:,.0f} km by {height:,.0f} "
            f"km, more than the {max_extent_km:g} km expected for a site plan.",
            "Look for a misplaced decimal point or wrong units in the "
            "corner coordinates."))
    return findings


def opaque_extent_metres(source: MBTiles, zoom: int) -> Optional[geo.MetreBounds]:
    """Box around the non-transparent pixels of one zoom.

    Only the tiles on the outer rows and columns are decoded.
    """
    from PIL import Image

    tiles = source.tile_addresses(zoom)
    if not tiles:
        return None
    xs, ys = [t[0] for t in tiles], [t[1] for t in tiles]
    edges = (min(xs), min(ys), max(xs), max(ys))
    left = top = math.inf
    right = bottom = -math.inf
    for x, y in tiles:
        if x not in (edges[0], edges[2]) and y not in (edges[1], edges[3]):
            continue
        with Image.open(io.BytesIO(source.get_tile(zoom, x, y))) as tile:
            box = tile.convert("RGBA").getchannel("A").getbbox()
        if box is None:
            continue
        left = min(left, x * geo.TILE_SIZE + box[0])
        top = min(top, y * geo.TILE_SIZE + box[1])
        right = max(right, x * geo.TILE_SIZE + box[2])
        bottom = max(bottom, y * geo.TILE_SIZE + box[3])
    if left is math.inf:
        return None
    min_x, max_y = geo.pixels_to_metres(left, top, zoom)
    max_x, min_y = geo.pixels_to_metres(right, bottom, zoom)
    return geo.MetreBounds(min_x, min_y, max_x, max_y)


def check_rotation(source: MBTiles, report: Report, georef: GeoReference) -> list[Finding]:
    """Was the rotation in the georeference applied to the tiles?

    Uses the ``overlay_rotation`` metadata when the file has it. Otherwise
    measures where the opaque pixels are: a rotated rectangle needs a larger
    bounding box than the same rectangle unrotated.
    """
    declared = georef.rotation_deg
    if abs(declared) < 0.05 or report.max_zoom is None:
        return []
    finding = Finding(
        "rotation-ignored", "error",
        f"The georeference rotates the image by {declared:.2f} degrees but "
        "the tiles were rendered without it. The overlay is centred "
        "correctly yet features drift further off the base map towards "
        "the edges.",
        "Apply the rotation when rendering: turn the box about its centre, "
        "counter-clockwise. With this tool, build without --ignore-rotation.")
    recorded = report.metadata.get("overlay_rotation")
    if recorded is not None:
        try:
            return [finding] if abs(float(recorded) - declared) > 0.05 else []
        except ValueError:
            pass
    extent = opaque_extent_metres(source, report.max_zoom)
    if extent is None:
        return []
    tolerance = 2.5 * geo.resolution(report.max_zoom)
    rotated, plain = georef.bounds_metres(), georef.unrotated_bounds_metres()

    def distance(a, b):
        return max(abs(p - q) for p, q in zip(a, b))

    if distance(extent, plain) <= tolerance < distance(rotated, plain) / 2:
        return [finding]
    return []


# --------------------------------------------------------------------------
# validate
# --------------------------------------------------------------------------

def validate_mbtiles(path, *, georef: Optional[GeoReference] = None,
                     max_size_mb: float = DEFAULT_MAX_SIZE_MB,
                     max_extent_km: float = DEFAULT_MAX_EXTENT_KM,
                     extra_findings: Iterable[Finding] = ()) -> Report:
    """Inspect an MBTiles file and attach findings.

    ``georef`` is the *correct* reading of the source georeference (rotation
    applied). When given, the tiles are also compared with it.
    """
    report = inspect_mbtiles(path)
    report.validated = True
    findings = list(extra_findings)
    if report.tile_count == 0:
        findings.append(Finding(
            "no-tiles", "error", "The file contains no tiles.",
            "Rebuild the file; check that the image overlaps the zoom range."))
    with MBTiles(path) as source:
        image_findings, sample_format = check_tile_images(source)
        findings += check_metadata(report, sample_format)
        reference = None
        if georef is not None and not (georef.is_mirrored or georef.anisotropy > 1.05):
            reference = tuple(georef.bounds_lonlat())
        findings += check_bounds(report, reference)
        findings += check_extent(report, max_extent_km)
        findings += check_zooms(report)
        findings += image_findings
        findings += check_size(report, max_size_mb)
        findings += check_native_zoom(report, georef)
        if georef is not None:
            for finding in check_georeference(georef, max_extent_km):
                if finding.code not in {f.code for f in findings}:
                    findings.append(finding)
            findings += check_rotation(source, report, georef)
    findings.sort(key=lambda f: SEVERITIES.index(f.severity))
    report.findings = findings
    return report


# --------------------------------------------------------------------------
# formatting
# --------------------------------------------------------------------------

def _size(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1e6:.2f} MB"
    if n >= 1_000:
        return f"{n / 1e3:.1f} kB"
    return f"{n} B"


def _summary_rows(report: Report) -> list[tuple[str, str]]:
    meta = report.metadata
    declared = f"{meta.get('minzoom', '?')}-{meta.get('maxzoom', '?')}"
    actual = f"{report.min_zoom}-{report.max_zoom}" if report.zooms else "none"
    rows = [
        ("File size", f"{_size(report.file_bytes)} ({report.file_bytes:,} bytes)"),
        ("Name", meta.get("name", "(missing)")),
        ("Format", meta.get("format", "(missing)")),
        ("Type", meta.get("type", "(missing)")),
        ("Zoom range", f"{actual} (metadata {declared})"),
        ("Tiles", f"{report.tile_count:,} ({_size(report.tile_bytes)} of tile data)"),
        ("Bounds, metadata", meta.get("bounds", "(missing)")),
        ("Bounds, tiles", ",".join(format_number(v) for v in report.tile_bounds)
         if report.tile_bounds else "(none)"),
        ("Center", meta.get("center", "(missing)")),
    ]
    for key, label in (("overlay_rotation", "Rotation applied"),
                       ("overlay_native_zoom", "Native zoom"),
                       ("overlay_source_size", "Source image")):
        if key in meta:
            rows.append((label, meta[key] + (" deg" if key == "overlay_rotation" else "")))
    return rows


def _result_line(report: Report) -> str:
    verdict = "FAIL" if report.errors else "PASS"
    return (f"{verdict} ({len(report.errors)} error(s), "
            f"{len(report.warnings)} warning(s))")


def format_text(report: Report) -> str:
    title = "Validation report" if report.validated else "MBTiles report"
    lines = [f"{title}: {report.path}", ""]
    lines += [f"  {label:<18}{value}" for label, value in _summary_rows(report)]
    lines += ["", "Tiles per zoom",
              "  zoom  tiles      bytes   avg/tile   x range          "
              "y range (XYZ)    m/px"]
    for z in report.zooms:
        lines.append(
            f"  {z.zoom:>4}  {z.tiles:>5}  {z.bytes:>9,}  {_size(z.bytes // z.tiles):>9}"
            f"   {f'{z.x_min}-{z.x_max}':<15}  {f'{z.y_min}-{z.y_max}':<15}"
            f"  {z.ground_resolution_m:g}")
    lines += ["", "Largest tiles"]
    lines += [f"  {t['zoom']}/{t['x']}/{t['y']}  {_size(t['bytes'])}"
              for t in report.largest_tiles] or ["  (none)"]
    if report.validated:
        lines += ["", "Findings"]
        for f in report.findings:
            lines.append(f"  [{f.severity.upper()}] {f.code}: {f.message}")
            if f.fix:
                lines.append(f"      fix: {f.fix}")
        if not report.findings:
            lines.append("  none")
        lines += ["", "Result: " + _result_line(report)]
    return "\n".join(lines) + "\n"


def format_markdown(report: Report) -> str:
    title = "Validation report" if report.validated else "MBTiles report"
    lines = [f"# {title}: `{report.path}`", ""]
    if report.validated:
        lines += [f"**Result: {_result_line(report)}**", ""]
    lines += ["| Property | Value |", "| --- | --- |"]
    lines += [f"| {label} | {value} |" for label, value in _summary_rows(report)]
    lines += ["", "## Tiles per zoom", "",
              "| Zoom | Tiles | Bytes | Average tile | X range | Y range (XYZ) | m/px |",
              "| ---: | ---: | ---: | ---: | --- | --- | ---: |"]
    for z in report.zooms:
        lines.append(
            f"| {z.zoom} | {z.tiles} | {z.bytes:,} | {_size(z.bytes // z.tiles)} | "
            f"{z.x_min}-{z.x_max} | {z.y_min}-{z.y_max} | {z.ground_resolution_m:g} |")
    lines += ["", "## Largest tiles", "", "| Tile (z/x/y) | Size |", "| --- | ---: |"]
    lines += [f"| {t['zoom']}/{t['x']}/{t['y']} | {_size(t['bytes'])} |"
              for t in report.largest_tiles]
    if report.validated:
        lines += ["", "## Findings", ""]
        if report.findings:
            lines += ["| Severity | Finding | What it means | Fix |",
                      "| --- | --- | --- | --- |"]
            lines += [f"| {f.severity} | `{f.code}` | {f.message} | {f.fix} |"
                      for f in report.findings]
        else:
            lines.append("No findings.")
    return "\n".join(lines) + "\n"


def format_report(report: Report, fmt: str = "text") -> str:
    if fmt == "json":
        return json.dumps(report.to_dict(), indent=2) + "\n"
    if fmt == "markdown":
        return format_markdown(report)
    if fmt == "text":
        return format_text(report)
    raise ValueError(f"unknown format: {fmt}")
