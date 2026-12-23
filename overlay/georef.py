"""Reading a georeference and turning it into one internal model.

Two input formats are understood:

* a small **JSON sidecar** with either the four corner coordinates of the
  image or its bounding box (plus an optional rotation);
* a **KML** file with a ``GroundOverlay``: ``LatLonBox`` with
  north/south/east/west and ``rotation``, or a ``gx:LatLonQuad``.

Both become a :class:`GeoReference`: an affine mapping from image pixels to
Web Mercator metres.

    X = a * col + b * row + c
    Y = d * col + e * row + f

``col`` and ``row`` are continuous image coordinates: ``(0, 0)`` is the
top-left corner of the top-left pixel and ``(width, height)`` is the
bottom-right corner of the bottom-right pixel.

Rotation follows KML: degrees, counter-clockwise, about the centre of the
box. It is applied in the Mercator plane, which is conformal, so a rotated
rectangle is still a rectangle on the ground.
"""

from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from . import geo

Point = tuple[float, float]

CORNER_NAMES = ("top_left", "top_right", "bottom_right", "bottom_left")


class GeoreferenceError(ValueError):
    """The georeference is missing, malformed or outside the valid range."""


@dataclass(frozen=True)
class GeoReference:
    """Affine mapping from image pixels to Web Mercator metres."""

    width: int
    height: int
    a: float
    b: float
    c: float
    d: float
    e: float
    f: float
    #: "corners" when four corners were given, "box" for bounds + rotation.
    source: str = "corners"
    #: Rotation stated in the source file, degrees counter-clockwise.
    declared_rotation: float = 0.0
    #: False when the declared rotation was deliberately left out.
    rotation_applied: bool = True
    #: How far the four corners are from a perfect parallelogram, in metres.
    corner_residual_m: float = 0.0
    #: The coordinates as written in the source, kept for diagnostics.
    declared: tuple = ()

    # ---------------------------------------------------------------- build

    @classmethod
    def from_corners_metres(
        cls,
        width: int,
        height: int,
        top_left: Point,
        top_right: Point,
        bottom_right: Point,
        bottom_left: Point,
        **extra,
    ) -> "GeoReference":
        """Least-squares affine through four corners given in metres.

        Three corners define an affine exactly. With four, the best fit has a
        closed form because the corners sit symmetrically around the image
        centre: average the two opposite edges for each axis.
        """
        if width <= 0 or height <= 0:
            raise GeoreferenceError("image size must be positive")
        tl, tr, br, bl = top_left, top_right, bottom_right, bottom_left
        a = ((tr[0] - tl[0]) + (br[0] - bl[0])) / (2 * width)
        d = ((tr[1] - tl[1]) + (br[1] - bl[1])) / (2 * width)
        b = ((bl[0] - tl[0]) + (br[0] - tr[0])) / (2 * height)
        e = ((bl[1] - tl[1]) + (br[1] - tr[1])) / (2 * height)
        mean_x = (tl[0] + tr[0] + br[0] + bl[0]) / 4
        mean_y = (tl[1] + tr[1] + br[1] + bl[1]) / 4
        c = mean_x - a * width / 2 - b * height / 2
        f = mean_y - d * width / 2 - e * height / 2
        if abs(a * e - b * d) < 1e-18:
            raise GeoreferenceError("the corners are collinear or coincide")
        residual = math.hypot(
            tl[0] - tr[0] + br[0] - bl[0], tl[1] - tr[1] + br[1] - bl[1]
        ) / 4
        return cls(width, height, a, b, c, d, e, f,
                   corner_residual_m=residual, **extra)

    @classmethod
    def from_corners_lonlat(
        cls,
        width: int,
        height: int,
        top_left: Point,
        top_right: Point,
        bottom_right: Point,
        bottom_left: Point,
    ) -> "GeoReference":
        """Georeference from four ``(lon, lat)`` corners."""
        corners = (top_left, top_right, bottom_right, bottom_left)
        projected = [_project(lon, lat, name)
                     for (lon, lat), name in zip(corners, CORNER_NAMES)]
        declared = tuple((float(lon), float(lat)) for lon, lat in corners)
        return cls.from_corners_metres(
            width, height, *projected, source="corners", declared=declared
        )

    @classmethod
    def from_box(
        cls,
        width: int,
        height: int,
        west: float,
        south: float,
        east: float,
        north: float,
        rotation: float = 0.0,
        apply_rotation: bool = True,
    ) -> "GeoReference":
        """Georeference from a box in degrees plus a KML-style rotation."""
        if not north > south:
            raise GeoreferenceError(
                f"north ({north}) must be greater than south ({south})"
            )
        if not east > west:
            raise GeoreferenceError(
                f"east ({east}) must be greater than west ({west}); boxes "
                "that cross the antimeridian are not supported"
            )
        if not -180.0 <= rotation <= 180.0:
            raise GeoreferenceError(f"rotation {rotation} is outside -180..180")
        min_x, min_y = _project(west, south, "south-west corner")
        max_x, max_y = _project(east, north, "north-east corner")
        corners = [(min_x, max_y), (max_x, max_y), (max_x, min_y), (min_x, min_y)]
        if apply_rotation and rotation:
            cx, cy = (min_x + max_x) / 2, (min_y + max_y) / 2
            cos_t = math.cos(math.radians(rotation))
            sin_t = math.sin(math.radians(rotation))
            corners = [
                (cx + (x - cx) * cos_t - (y - cy) * sin_t,
                 cy + (x - cx) * sin_t + (y - cy) * cos_t)
                for x, y in corners
            ]
        return cls.from_corners_metres(
            width, height, *corners,
            source="box",
            declared_rotation=float(rotation),
            rotation_applied=bool(apply_rotation or not rotation),
            declared=(float(west), float(south), float(east), float(north),
                      float(rotation)),
        )

    # ------------------------------------------------------------- mapping

    def pixel_to_metres(self, col: float, row: float) -> Point:
        return (self.a * col + self.b * row + self.c,
                self.d * col + self.e * row + self.f)

    @property
    def inverse(self) -> tuple[float, float, float, float, float, float]:
        """Coefficients of the metres -> pixel mapping.

        ``col = ia*X + ib*Y + ic`` and ``row = id*X + ie*Y + if``.
        """
        det = self.a * self.e - self.b * self.d
        ia, ib = self.e / det, -self.b / det
        id_, ie = -self.d / det, self.a / det
        ic = -(ia * self.c + ib * self.f)
        if_ = -(id_ * self.c + ie * self.f)
        return ia, ib, ic, id_, ie, if_

    def metres_to_pixel(self, x: float, y: float) -> Point:
        ia, ib, ic, id_, ie, if_ = self.inverse
        return ia * x + ib * y + ic, id_ * x + ie * y + if_

    def pixel_to_lonlat(self, col: float, row: float) -> Point:
        return geo.metres_to_lonlat(*self.pixel_to_metres(col, row))

    # ------------------------------------------------------------ geometry

    def corners_metres(self) -> list[Point]:
        """Top-left, top-right, bottom-right, bottom-left in metres."""
        w, h = self.width, self.height
        return [self.pixel_to_metres(*p) for p in ((0, 0), (w, 0), (w, h), (0, h))]

    def corners_lonlat(self) -> list[Point]:
        return [geo.metres_to_lonlat(x, y) for x, y in self.corners_metres()]

    def bounds_metres(self) -> geo.MetreBounds:
        """Axis-aligned box around the (possibly rotated) footprint."""
        xs, ys = zip(*self.corners_metres())
        return geo.MetreBounds(min(xs), min(ys), max(xs), max(ys))

    def bounds_lonlat(self) -> geo.LonLatBounds:
        return geo.metre_bounds_to_lonlat(self.bounds_metres())

    def center_metres(self) -> Point:
        return self.pixel_to_metres(self.width / 2, self.height / 2)

    def center_lonlat(self) -> Point:
        return geo.metres_to_lonlat(*self.center_metres())

    def unrotated_bounds_metres(self) -> geo.MetreBounds:
        """The box the image would occupy with the rotation taken out."""
        cx, cy = self.center_metres()
        px, py = self.pixel_size
        half_w, half_h = px * self.width / 2, py * self.height / 2
        return geo.MetreBounds(cx - half_w, cy - half_h, cx + half_w, cy + half_h)

    @property
    def pixel_size(self) -> tuple[float, float]:
        """Size of one source pixel in projected metres (along cols, rows)."""
        return math.hypot(self.a, self.d), math.hypot(self.b, self.e)

    @property
    def ground_pixel_size(self) -> float:
        """Approximate size of one source pixel on the ground, in metres."""
        _, lat = self.center_lonlat()
        return min(self.pixel_size) * math.cos(math.radians(lat))

    @property
    def rotation_deg(self) -> float:
        """Rotation actually present in the mapping, counter-clockwise."""
        return math.degrees(math.atan2(self.d, self.a))

    @property
    def is_mirrored(self) -> bool:
        """True when the image would be drawn as its mirror image.

        A normal mapping sends columns east and rows south, which gives a
        negative determinant. A positive one means a reflection.
        """
        return self.a * self.e - self.b * self.d > 0

    @property
    def anisotropy(self) -> float:
        """Ratio between the two pixel sizes; 1.0 means square pixels."""
        px, py = self.pixel_size
        return max(px, py) / min(px, py)

    def with_lat_lon_swapped(self) -> Optional["GeoReference"]:
        """The same declaration read with latitude and longitude exchanged.

        Used by validation to test the hypothesis "the author mixed up the
        coordinate order". Returns ``None`` when the swapped reading is not
        a valid georeference.
        """
        try:
            if self.source == "corners":
                swapped = [(lat, lon) for lon, lat in self.declared]
                return GeoReference.from_corners_lonlat(
                    self.width, self.height, *swapped)
            west, south, east, north, rotation = self.declared
            return GeoReference.from_box(
                self.width, self.height, south, west, north, east, rotation)
        except (GeoreferenceError, ValueError):
            return None


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _project(lon: float, lat: float, label: str) -> Point:
    try:
        lon, lat = float(lon), float(lat)
    except (TypeError, ValueError):
        raise GeoreferenceError(f"{label}: coordinates must be numbers") from None
    if not -180.0 <= lon <= 180.0 or not -90.0 <= lat <= 90.0:
        raise GeoreferenceError(
            f"{label}: longitude {lon}, latitude {lat} is not a valid "
            "position (longitude -180..180, latitude -90..90); check the "
            "order of the coordinates"
        )
    try:
        return geo.lonlat_to_metres(lon, lat)
    except ValueError as exc:
        raise GeoreferenceError(f"{label}: {exc}") from None


def _image_size(base: Path, explicit: Optional[Sequence[int]],
                declared: Optional[Sequence[int]],
                image_ref: Optional[str]) -> tuple[int, int]:
    """Image size from, in order: the caller, the file, the linked image."""
    if explicit:
        return int(explicit[0]), int(explicit[1])
    if declared:
        try:
            return int(declared[0]), int(declared[1])
        except (TypeError, ValueError, IndexError):
            raise GeoreferenceError('"size" must be [width, height]') from None
    if image_ref:
        candidate = base.parent / image_ref
        if candidate.is_file():
            from PIL import Image
            with Image.open(candidate) as image:
                return image.size
    raise GeoreferenceError(
        f"{base.name}: the image size is unknown; pass the image, or add "
        '"size": [width, height] to the sidecar'
    )


# --------------------------------------------------------------------------
# JSON sidecar
# --------------------------------------------------------------------------

def load_sidecar(path, image_size: Optional[Sequence[int]] = None,
                 apply_rotation: bool = True) -> GeoReference:
    """Read a JSON sidecar.

    Either four corners, each ``[lon, lat]``::

        {"image": "plan.png", "size": [2000, 1400],
         "corners": {"top_left": [...], "top_right": [...],
                     "bottom_right": [...], "bottom_left": [...]}}

    or a box with an optional rotation (degrees counter-clockwise)::

        {"image": "plan.png",
         "bounds": {"west": ..., "south": ..., "east": ..., "north": ...},
         "rotation": 8.0}
    """
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GeoreferenceError(f"{path.name}: not valid JSON ({exc})") from None
    if not isinstance(data, dict):
        raise GeoreferenceError(f"{path.name}: expected a JSON object")
    width, height = _image_size(path, image_size, data.get("size"), data.get("image"))
    declared = data.get("size")
    if image_size and declared and tuple(declared) != (width, height):
        raise GeoreferenceError(
            f"{path.name}: the sidecar is for a {declared[0]}x{declared[1]} "
            f"image but the image is {width}x{height}")

    if "corners" in data:
        corners = data["corners"]
        try:
            points = [(float(corners[name][0]), float(corners[name][1]))
                      for name in CORNER_NAMES]
        except (KeyError, IndexError, TypeError, ValueError):
            raise GeoreferenceError(
                f"{path.name}: \"corners\" needs {', '.join(CORNER_NAMES)}, "
                "each as [lon, lat]"
            ) from None
        return GeoReference.from_corners_lonlat(width, height, *points)

    if "bounds" in data:
        bounds = data["bounds"]
        try:
            box = [float(bounds[k]) for k in ("west", "south", "east", "north")]
            rotation = float(data.get("rotation", 0.0))
        except (KeyError, TypeError, ValueError):
            raise GeoreferenceError(
                f"{path.name}: \"bounds\" needs west, south, east and north"
            ) from None
        return GeoReference.from_box(width, height, *box, rotation=rotation,
                                     apply_rotation=apply_rotation)

    raise GeoreferenceError(f'{path.name}: needs either "corners" or "bounds"')


# --------------------------------------------------------------------------
# KML GroundOverlay
# --------------------------------------------------------------------------

def _local(tag: str) -> str:
    """Element name without its XML namespace."""
    return tag.rsplit("}", 1)[-1]


def _child(element, name: str):
    for child in element:
        if _local(child.tag) == name:
            return child
    return None


def _number(element, name: str, default: Optional[float] = None) -> float:
    child = _child(element, name)
    if child is None or not (child.text or "").strip():
        if default is not None:
            return default
        raise GeoreferenceError(f"KML: <{name}> is missing")
    try:
        return float(child.text.strip())
    except ValueError:
        raise GeoreferenceError(
            f"KML: <{name}> is not a number: {child.text!r}") from None


def load_kml(path, image_size: Optional[Sequence[int]] = None,
             apply_rotation: bool = True) -> GeoReference:
    """Read the first ``GroundOverlay`` of a KML file.

    ``apply_rotation=False`` reproduces the common mistake of reading only
    north/south/east/west and dropping ``<rotation>``; the declared value is
    still recorded so validation can report it.
    """
    path = Path(path)
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise GeoreferenceError(f"{path.name}: not valid XML ({exc})") from None
    overlay = next((el for el in root.iter() if _local(el.tag) == "GroundOverlay"), None)
    if overlay is None:
        raise GeoreferenceError(f"{path.name}: no GroundOverlay element")

    image_ref = None
    icon = _child(overlay, "Icon")
    if icon is not None:
        href = _child(icon, "href")
        if href is not None and href.text:
            image_ref = href.text.strip()
    width, height = _image_size(path, image_size, None, image_ref)

    box = _child(overlay, "LatLonBox")
    if box is not None:
        return GeoReference.from_box(
            width, height,
            west=_number(box, "west"), south=_number(box, "south"),
            east=_number(box, "east"), north=_number(box, "north"),
            rotation=_number(box, "rotation", 0.0),
            apply_rotation=apply_rotation,
        )

    quad = _child(overlay, "LatLonQuad")
    if quad is not None:
        coordinates = _child(quad, "coordinates")
        try:
            points = [tuple(float(v) for v in item.split(",")[:2])
                      for item in (coordinates.text or "").split()]
            if len(points) != 4 or any(len(p) != 2 for p in points):
                raise ValueError
        except (AttributeError, ValueError):
            raise GeoreferenceError(
                f"{path.name}: LatLonQuad needs four lon,lat pairs") from None
        # KML order is counter-clockwise from the lower-left corner.
        bottom_left, bottom_right, top_right, top_left = points
        return GeoReference.from_corners_lonlat(
            width, height, top_left, top_right, bottom_right, bottom_left)

    raise GeoreferenceError(
        f"{path.name}: the GroundOverlay has no LatLonBox or LatLonQuad")


def load_georeference(path, image_size: Optional[Sequence[int]] = None,
                      apply_rotation: bool = True) -> GeoReference:
    """Read a georeference, choosing the parser from the file extension."""
    path = Path(path)
    if not path.is_file():
        raise GeoreferenceError(f"georeference file not found: {path}")
    suffix = path.suffix.lower()
    if suffix == ".kml":
        return load_kml(path, image_size, apply_rotation)
    if suffix == ".json":
        return load_sidecar(path, image_size, apply_rotation)
    raise GeoreferenceError(
        f"{path.name}: unsupported georeference format (use .json or .kml)")


def read_labels(path) -> tuple[str, str]:
    """``(name, description)`` stated in a sidecar or KML, or empty strings."""
    path = Path(path)
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            return str(data.get("name", "")), str(data.get("description", ""))
        root = ET.parse(path).getroot()
        overlay = next(el for el in root.iter() if _local(el.tag) == "GroundOverlay")
        texts = []
        for tag in ("name", "description"):
            child = _child(overlay, tag)
            texts.append((child.text or "").strip() if child is not None else "")
        return texts[0], texts[1]
    except (OSError, ValueError, AttributeError, StopIteration, ET.ParseError):
        return "", ""


def find_georeference(image_path) -> Optional[Path]:
    """A ``.json`` or ``.kml`` file next to the image with the same name."""
    image_path = Path(image_path)
    for suffix in (".json", ".kml"):
        candidate = image_path.with_suffix(suffix)
        if candidate.is_file():
            return candidate
    return None
