"""Web Mercator maths from first principles.

Four coordinate spaces are used, always in this order:

1. **Degrees** - longitude and latitude on the WGS 84 ellipsoid.
2. **Metres** - Web Mercator (EPSG:3857). The earth is treated as a sphere of
   radius 6 378 137 m, x grows east, y grows north, and the origin is where
   the equator meets the prime meridian. The world is a square that spans
   ``-ORIGIN_SHIFT_M .. +ORIGIN_SHIFT_M`` on both axes.
3. **Pixels** - the same square at a zoom level, ``256 * 2**zoom`` pixels on
   a side, origin at the top-left (north-west) corner, y grows *south*.
4. **Tiles** - pixels divided by 256. ``(x, y)`` here is always the XYZ
   convention used by web maps (row 0 at the top). MBTiles stores rows in the
   TMS convention (row 0 at the bottom); :func:`flip_row` converts.

Longitude always comes before latitude, matching the (x, y) order.
"""

from __future__ import annotations

import math
from typing import Iterator, NamedTuple

EARTH_RADIUS_M = 6378137.0
#: Half the width of the projected world: pi * R = 20 037 508.34 m.
ORIGIN_SHIFT_M = math.pi * EARTH_RADIUS_M
TILE_SIZE = 256
#: Metres per pixel at zoom 0 on the equator: 156 543.03 m.
INITIAL_RESOLUTION = 2 * ORIGIN_SHIFT_M / TILE_SIZE
#: Latitude at which the projected world becomes a square: 85.0511 degrees.
MAX_LATITUDE = math.degrees(2 * math.atan(math.exp(math.pi)) - math.pi / 2)
MAX_ZOOM = 24


class LonLatBounds(NamedTuple):
    """A box in degrees, in the order MBTiles metadata uses."""

    west: float
    south: float
    east: float
    north: float


class MetreBounds(NamedTuple):
    """A box in Web Mercator metres."""

    min_x: float
    min_y: float
    max_x: float
    max_y: float


class TileRange(NamedTuple):
    """Inclusive range of XYZ tiles at one zoom."""

    x_min: int
    y_min: int
    x_max: int
    y_max: int

    @property
    def count(self) -> int:
        return (self.x_max - self.x_min + 1) * (self.y_max - self.y_min + 1)


# --------------------------------------------------------------------------
# degrees <-> metres
# --------------------------------------------------------------------------

def lonlat_to_metres(lon: float, lat: float) -> tuple[float, float]:
    """Project degrees to Web Mercator metres.

    ``x = R * lon`` and ``y = R * ln(tan(pi/4 + lat/2))`` with angles in
    radians. Latitudes beyond +-85.0511 fall outside the square world and
    are rejected rather than silently clamped.
    """
    if not -180.0 <= lon <= 180.0:
        raise ValueError(f"longitude {lon} is outside -180..180")
    if abs(lat) > MAX_LATITUDE + 1e-9:
        raise ValueError(
            f"latitude {lat} is outside the Web Mercator range "
            f"+-{MAX_LATITUDE:.4f}"
        )
    lat = max(-MAX_LATITUDE, min(MAX_LATITUDE, lat))
    x = EARTH_RADIUS_M * math.radians(lon)
    y = EARTH_RADIUS_M * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    return x, y


def metres_to_lonlat(x: float, y: float) -> tuple[float, float]:
    """Inverse of :func:`lonlat_to_metres`."""
    lon = math.degrees(x / EARTH_RADIUS_M)
    lat = math.degrees(2 * math.atan(math.exp(y / EARTH_RADIUS_M)) - math.pi / 2)
    return lon, lat


# --------------------------------------------------------------------------
# resolution
# --------------------------------------------------------------------------

def resolution(zoom: float) -> float:
    """Projected metres per pixel at a zoom (true on the equator only)."""
    return INITIAL_RESOLUTION / (2 ** zoom)


def ground_resolution(lat: float, zoom: float) -> float:
    """Real metres on the ground per pixel at a latitude.

    Mercator stretches distances by ``1 / cos(lat)``, so one pixel covers
    less ground away from the equator.
    """
    return resolution(zoom) * math.cos(math.radians(lat))


def zoom_for_resolution(metres_per_pixel: float) -> float:
    """Fractional zoom at which one pixel spans this many projected metres."""
    if metres_per_pixel <= 0:
        raise ValueError("resolution must be positive")
    return math.log2(INITIAL_RESOLUTION / metres_per_pixel)


# --------------------------------------------------------------------------
# metres <-> pixels <-> tiles
# --------------------------------------------------------------------------

def metres_to_pixels(x: float, y: float, zoom: int) -> tuple[float, float]:
    """Metres to pixel coordinates at a zoom (origin top-left, y down)."""
    res = resolution(zoom)
    return (x + ORIGIN_SHIFT_M) / res, (ORIGIN_SHIFT_M - y) / res


def pixels_to_metres(px: float, py: float, zoom: int) -> tuple[float, float]:
    """Inverse of :func:`metres_to_pixels`."""
    res = resolution(zoom)
    return px * res - ORIGIN_SHIFT_M, ORIGIN_SHIFT_M - py * res


def pixels_to_tile(px: float, py: float) -> tuple[int, int]:
    """The XYZ tile that contains a pixel."""
    return int(math.floor(px / TILE_SIZE)), int(math.floor(py / TILE_SIZE))


def _clamp_tile(index: int, zoom: int) -> int:
    return max(0, min((1 << zoom) - 1, index))


def metres_to_tile(x: float, y: float, zoom: int) -> tuple[int, int]:
    """The XYZ tile that contains a point given in metres."""
    tx, ty = pixels_to_tile(*metres_to_pixels(x, y, zoom))
    return _clamp_tile(tx, zoom), _clamp_tile(ty, zoom)


def lonlat_to_tile(lon: float, lat: float, zoom: int) -> tuple[int, int]:
    """The XYZ tile that contains a point given in degrees."""
    return metres_to_tile(*lonlat_to_metres(lon, lat), zoom)


def tile_bounds_metres(zoom: int, x: int, y: int) -> MetreBounds:
    """Extent of an XYZ tile in metres."""
    min_x, max_y = pixels_to_metres(x * TILE_SIZE, y * TILE_SIZE, zoom)
    max_x, min_y = pixels_to_metres((x + 1) * TILE_SIZE, (y + 1) * TILE_SIZE, zoom)
    return MetreBounds(min_x, min_y, max_x, max_y)


def tile_bounds_lonlat(zoom: int, x: int, y: int) -> LonLatBounds:
    """Extent of an XYZ tile in degrees."""
    b = tile_bounds_metres(zoom, x, y)
    west, south = metres_to_lonlat(b.min_x, b.min_y)
    east, north = metres_to_lonlat(b.max_x, b.max_y)
    return LonLatBounds(west, south, east, north)


def flip_row(zoom: int, row: int) -> int:
    """Convert a tile row between XYZ (top origin) and TMS (bottom origin).

    The operation is its own inverse: ``flip_row(z, flip_row(z, y)) == y``.
    """
    return (1 << zoom) - 1 - row


# --------------------------------------------------------------------------
# covering tiles
# --------------------------------------------------------------------------

def tile_range(bounds: MetreBounds, zoom: int) -> TileRange:
    """Inclusive XYZ tile range that covers a box given in metres.

    A box edge that sits exactly on a tile boundary does not pull in the
    neighbouring tile.
    """
    px_min, py_min = metres_to_pixels(bounds.min_x, bounds.max_y, zoom)
    px_max, py_max = metres_to_pixels(bounds.max_x, bounds.min_y, zoom)
    # A billionth of a tile absorbs floating point noise on shared edges.
    eps = 1e-9
    x_min = _clamp_tile(int(math.floor(px_min / TILE_SIZE + eps)), zoom)
    y_min = _clamp_tile(int(math.floor(py_min / TILE_SIZE + eps)), zoom)
    x_max = _clamp_tile(int(math.ceil(px_max / TILE_SIZE - eps)) - 1, zoom)
    y_max = _clamp_tile(int(math.ceil(py_max / TILE_SIZE - eps)) - 1, zoom)
    return TileRange(x_min, y_min, max(x_min, x_max), max(y_min, y_max))


def tiles_covering(bounds: MetreBounds, zoom: int) -> Iterator[tuple[int, int]]:
    """Yield every XYZ tile ``(x, y)`` that covers a box, row by row."""
    r = tile_range(bounds, zoom)
    for y in range(r.y_min, r.y_max + 1):
        for x in range(r.x_min, r.x_max + 1):
            yield x, y


def lonlat_bounds_to_metres(bounds: LonLatBounds) -> MetreBounds:
    """Project a box in degrees to a box in metres."""
    min_x, min_y = lonlat_to_metres(bounds.west, bounds.south)
    max_x, max_y = lonlat_to_metres(bounds.east, bounds.north)
    return MetreBounds(min_x, min_y, max_x, max_y)


def metre_bounds_to_lonlat(bounds: MetreBounds) -> LonLatBounds:
    """Unproject a box in metres to a box in degrees."""
    west, south = metres_to_lonlat(bounds.min_x, bounds.min_y)
    east, north = metres_to_lonlat(bounds.max_x, bounds.max_y)
    return LonLatBounds(west, south, east, north)
