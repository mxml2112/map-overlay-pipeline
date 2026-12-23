"""The fictional site used by the examples: "Example Yard".

Everything here is synthetic. The plan is drawn with Pillow primitives and
placed at invented coordinates in open ocean in the South Atlantic, so it
cannot be mistaken for a real facility. Two equivalent georeferences are
written next to it:

* ``example_yard.json`` - the four corner coordinates;
* ``example_yard.kml``  - a ``GroundOverlay`` with a ``LatLonBox`` and a
  rotation of 8 degrees.

Both describe the same placement, which the test suite verifies.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import geo
from .georef import GeoReference

WIDTH, HEIGHT = 2000, 1400
#: Ground size of one pixel in metres: the plan covers 500 m x 350 m.
GROUND_PIXEL_M = 0.25
CENTER_LON, CENTER_LAT = -30.0, -20.0
#: Degrees counter-clockwise, as in KML.
ROTATION_DEG = 8.0
SITE_NAME = "Example Yard"
OWNER = "MXML Snoopy Company"
BASENAME = "example_yard"

# Flat colours keep the tiles small.
SAND = (233, 228, 212)
GROUND = (242, 239, 228)
GRID = (205, 198, 178)
INK = (40, 44, 52)
ROAD = (128, 130, 136)
ROAD_EDGE = (92, 94, 100)
WHITE = (255, 255, 255)
BUILDING = (178, 192, 208)
BUILDING_DARK = (120, 136, 156)
FENCE = (70, 96, 70)
ZONES = {
    "A": (66, 133, 244),
    "B": (234, 134, 35),
    "C": (52, 168, 83),
    "D": (156, 91, 196),
}
CONTAINERS = [(190, 70, 60), (60, 110, 170), (215, 170, 60), (70, 140, 100)]


def _font(size: int):
    return ImageFont.load_default(size=size)


def _label(draw, xy, text, size=26, fill=INK, anchor="mm"):
    draw.text(xy, text, font=_font(size), fill=fill, anchor=anchor)


def _dashed(draw, start, end, fill, width=3, dash=22, gap=16):
    """Dashed straight line between two points."""
    (x0, y0), (x1, y1) = start, end
    length = math.hypot(x1 - x0, y1 - y0)
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    pos = 0.0
    while pos < length:
        stop = min(pos + dash, length)
        draw.line([(x0 + ux * pos, y0 + uy * pos), (x0 + ux * stop, y0 + uy * stop)],
                  fill=fill, width=width)
        pos += dash + gap


def _building(draw, box, name, size=26):
    x0, y0, x1, y1 = box
    draw.rectangle(box, fill=BUILDING, outline=INK, width=3)
    draw.line([(x0, (y0 + y1) // 2), (x1, (y0 + y1) // 2)], fill=BUILDING_DARK, width=2)
    _label(draw, ((x0 + x1) // 2, (y0 + y1) // 2 - size), name, size)


def _zone(draw, box, key, title):
    colour = ZONES[key]
    draw.rectangle(box, fill=colour + (34,), outline=colour + (255,), width=4)
    x0, y0, _, _ = box
    draw.rectangle((x0, y0, x0 + 330, y0 + 36), fill=colour + (255,))
    _label(draw, (x0 + 10, y0 + 18), f"ZONE {key} - {title}", 22, WHITE, "lm")


def draw_site_plan() -> Image.Image:
    """Draw the fictional site plan (2000 x 1400 px, 0.25 m per pixel)."""
    image = Image.new("RGB", (WIDTH, HEIGHT), SAND)
    draw = ImageDraw.Draw(image, "RGBA")

    # Site area and reference grid (50 m squares, lettered like a drawing).
    draw.rectangle((60, 60, 1940, 1340), fill=GROUND)
    for i, x in enumerate(range(0, WIDTH + 1, 200)):
        draw.line([(x, 0), (x, HEIGHT)], fill=GRID, width=1)
        if x < WIDTH:
            _label(draw, (x + 100, 30), "ABCDEFGHIJ"[i], 24, ROAD_EDGE)
    for i, y in enumerate(range(0, HEIGHT + 1, 200)):
        draw.line([(0, y), (WIDTH, y)], fill=GRID, width=1)
        if y < HEIGHT:
            _label(draw, (30, y + 150), str(i + 1), 24, ROAD_EDGE)

    # Zones.
    _zone(draw, (100, 100, 880, 600), "A", "STORAGE")
    _zone(draw, (1030, 100, 1900, 600), "B", "MAINTENANCE")
    _zone(draw, (1030, 760, 1900, 1140), "C", "LAYDOWN")
    _zone(draw, (100, 760, 880, 1140), "D", "ADMIN & PARKING")

    # Roads: one main road east-west, one service road north-south.
    draw.rectangle((0, 640, WIDTH, 720), fill=ROAD, outline=ROAD_EDGE, width=3)
    draw.rectangle((920, 60, 990, 1150), fill=ROAD, outline=ROAD_EDGE, width=3)
    draw.rectangle((923, 643, 987, 717), fill=ROAD)
    _dashed(draw, (0, 680), (WIDTH, 680), WHITE, 4, 40, 30)
    _dashed(draw, (955, 70), (955, 630), WHITE, 3, 30, 24)
    _dashed(draw, (955, 730), (955, 1140), WHITE, 3, 30, 24)
    _label(draw, (480, 662), "MAIN ROAD", 20, WHITE)
    _label(draw, (1500, 700), "MAIN ROAD", 20, WHITE)

    # Zone A: two warehouses and a loading apron.
    _building(draw, (140, 160, 520, 420), "Warehouse 1")
    _building(draw, (560, 160, 840, 420), "Warehouse 2")
    draw.rectangle((140, 450, 840, 520), fill=(214, 214, 210), outline=ROAD_EDGE, width=2)
    for x in range(140, 840, 70):
        draw.line([(x, 450), (x, 520)], fill=ROAD_EDGE, width=2)
    _label(draw, (490, 560), "Loading apron", 22)

    # Zone B: workshop, fuel bay with three tanks, wash bay.
    _building(draw, (1080, 160, 1480, 400), "Workshop")
    draw.rectangle((1540, 150, 1860, 410), outline=(170, 60, 50), width=4)
    for cx, cy in ((1620, 220), (1750, 220), (1620, 340)):
        draw.ellipse((cx - 46, cy - 46, cx + 46, cy + 46), fill=(226, 226, 230),
                     outline=INK, width=3)
        draw.line([(cx - 46, cy), (cx + 46, cy)], fill=BUILDING_DARK, width=2)
    _label(draw, (1760, 340), "Fuel bay", 22)
    draw.rectangle((1080, 450, 1400, 560), fill=(196, 222, 232), outline=INK, width=3)
    _label(draw, (1240, 505), "Wash bay", 22)

    # Zone C: laydown yard with hatching and stacked containers.
    yard = (1070, 820, 1860, 1100)
    draw.rectangle(yard, fill=(226, 220, 200), outline=INK, width=3)
    for offset in range(-280, 790, 40):
        x_start = yard[0] + max(offset, 0)
        y_start = yard[1] + max(-offset, 0)
        x_end = min(yard[0] + offset + 280, yard[2])
        y_end = yard[1] + (x_end - yard[0] - offset)
        draw.line([(x_start, y_start), (x_end, y_end)], fill=(206, 198, 172), width=2)
    for i in range(10):
        x = 1100 + (i % 5) * 150
        y = 850 + (i // 5) * 130
        draw.rectangle((x, y, x + 120, y + 48), fill=CONTAINERS[i % 4], outline=INK, width=2)
        draw.rectangle((x, y + 54, x + 120, y + 102), fill=CONTAINERS[(i + 2) % 4],
                       outline=INK, width=2)
    _label(draw, (1465, 1106), "Laydown yard", 22, anchor="mt")

    # Zone D: office, car park, muster point.
    _building(draw, (140, 820, 430, 1000), "Office")
    draw.rectangle((480, 820, 840, 1060), fill=(210, 210, 206), outline=ROAD_EDGE, width=3)
    for x in range(480, 840, 45):
        draw.line([(x, 820), (x, 900)], fill=WHITE, width=3)
        draw.line([(x, 980), (x, 1060)], fill=WHITE, width=3)
    _label(draw, (660, 940), "Car park", 22)
    draw.ellipse((205, 1030, 285, 1110), fill=(52, 168, 83), outline=INK, width=3)
    _label(draw, (245, 1070), "M", 34, WHITE)
    _label(draw, (300, 1070), "Muster point", 22, anchor="lm")

    # Gatehouse and boundary fence with a gate on the main road.
    draw.rectangle((70, 560, 160, 630), fill=BUILDING, outline=INK, width=3)
    _label(draw, (115, 595), "Gate", 20)
    for start, end in (((60, 60), (1940, 60)), ((1940, 60), (1940, 640)),
                       ((1940, 720), (1940, 1340)), ((1940, 1340), (60, 1340)),
                       ((60, 1340), (60, 720)), ((60, 640), (60, 60))):
        _dashed(draw, start, end, FENCE, 5, 26, 12)

    # Bottom strip: scale bar, north arrow, title block.
    draw.rectangle((100, 1250, 500, 1266), fill=WHITE, outline=INK, width=2)
    draw.rectangle((100, 1250, 300, 1266), fill=INK)
    for x, text in ((100, "0"), (300, "50 m"), (500, "100 m")):
        _label(draw, (x, 1288), text, 20)
    _label(draw, (100, 1222), "Scale: 1 px = 0.25 m", 20, anchor="lm")

    _north_arrow(draw, (760, 1245), 62)

    draw.rectangle((1250, 1170, 1920, 1320), fill=WHITE, outline=INK, width=3)
    draw.line([(1250, 1228), (1920, 1228)], fill=INK, width=2)
    _label(draw, (1270, 1199), "EXAMPLE YARD - SITE PLAN", 34, anchor="lm")
    _label(draw, (1270, 1254), OWNER, 24, anchor="lm")
    _label(draw, (1270, 1292), "Fictional site drawn by code. Not a real facility.",
           20, ROAD_EDGE, "lm")

    # Registration marks: one colour per corner makes flips easy to spot.
    for (x, y), colour in (((0, 0), (220, 40, 40)), ((WIDTH - 28, 0), (40, 160, 60)),
                           ((WIDTH - 28, HEIGHT - 28), (40, 80, 220)),
                           ((0, HEIGHT - 28), (240, 150, 20))):
        draw.rectangle((x, y, x + 27, y + 27), fill=colour)
    draw.rectangle((0, 0, WIDTH - 1, HEIGHT - 1), outline=INK, width=2)
    return image


def _north_arrow(draw, centre, radius):
    """Arrow pointing to true north.

    The plan is rotated 8 degrees counter-clockwise on the map, so true
    north is 8 degrees clockwise from "up" on the drawing. On the finished
    map the arrow points straight up, which makes a handy visual check.
    """
    cx, cy = centre
    theta = math.radians(ROTATION_DEG)

    def rotate(dx, dy):
        return (cx + dx * math.cos(theta) - dy * math.sin(theta),
                cy + dx * math.sin(theta) + dy * math.cos(theta))

    draw.ellipse((cx - radius - 14, cy - radius - 14, cx + radius + 14, cy + radius + 14),
                 fill=WHITE, outline=INK, width=3)
    tip, tail = rotate(0, -radius), rotate(0, radius * 0.55)
    left, right = rotate(-radius * 0.42, radius * 0.75), rotate(radius * 0.42, radius * 0.75)
    draw.polygon([tip, left, tail], fill=INK)
    draw.polygon([tip, right, tail], fill=WHITE, outline=INK)
    draw.line([tip, right, tail, tip], fill=INK, width=2)
    _label(draw, (cx + radius + 34, cy), "N", 36, anchor="lm")


# --------------------------------------------------------------------------
# georeference
# --------------------------------------------------------------------------

def sample_box() -> tuple[float, float, float, float]:
    """``(west, south, east, north)`` of the unrotated plan in degrees.

    Mercator stretches lengths by ``1 / cos(latitude)``, so 0.25 m on the
    ground is slightly more than 0.25 projected metres.
    """
    pixel = GROUND_PIXEL_M / math.cos(math.radians(CENTER_LAT))
    cx, cy = geo.lonlat_to_metres(CENTER_LON, CENTER_LAT)
    west, south = geo.metres_to_lonlat(cx - WIDTH * pixel / 2, cy - HEIGHT * pixel / 2)
    east, north = geo.metres_to_lonlat(cx + WIDTH * pixel / 2, cy + HEIGHT * pixel / 2)
    return tuple(round(v, 8) for v in (west, south, east, north))


def sample_georeference() -> GeoReference:
    return GeoReference.from_box(WIDTH, HEIGHT, *sample_box(), rotation=ROTATION_DEG)


def sidecar_text() -> str:
    corners = sample_georeference().corners_lonlat()
    names = ("top_left", "top_right", "bottom_right", "bottom_left")
    data = {
        "name": SITE_NAME,
        "description": f"Fictional site plan of {SITE_NAME}, {OWNER}. "
                       "Synthetic data at invented coordinates in open ocean.",
        "image": f"{BASENAME}.png",
        "size": [WIDTH, HEIGHT],
        "crs": "EPSG:4326",
        "coordinate_order": "lon, lat",
        "corners": {name: [round(lon, 8), round(lat, 8)]
                    for name, (lon, lat) in zip(names, corners)},
    }
    return json.dumps(data, indent=2) + "\n"


def kml_text() -> str:
    west, south, east, north = sample_box()
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <GroundOverlay>
    <name>{SITE_NAME}</name>
    <description>Fictional site plan of {SITE_NAME}, {OWNER}. Synthetic data at invented coordinates in open ocean.</description>
    <Icon>
      <href>{BASENAME}.png</href>
    </Icon>
    <LatLonBox>
      <north>{north:.8f}</north>
      <south>{south:.8f}</south>
      <east>{east:.8f}</east>
      <west>{west:.8f}</west>
      <rotation>{ROTATION_DEG:g}</rotation>
    </LatLonBox>
  </GroundOverlay>
</kml>
"""


def write_sample(out_dir, thumbnail=None, thumbnail_width: int = 1000) -> list[Path]:
    """Write the plan, its sidecar and its KML; returns the paths written."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    image = draw_site_plan()
    paths = [out_dir / f"{BASENAME}.png", out_dir / f"{BASENAME}.json",
             out_dir / f"{BASENAME}.kml"]
    image.save(paths[0], optimize=True)
    paths[1].write_text(sidecar_text(), encoding="utf-8", newline="\n")
    paths[2].write_text(kml_text(), encoding="utf-8", newline="\n")
    if thumbnail:
        thumbnail = Path(thumbnail)
        thumbnail.parent.mkdir(parents=True, exist_ok=True)
        height = round(HEIGHT * thumbnail_width / WIDTH)
        small = image.resize((thumbnail_width, height), Image.Resampling.LANCZOS)
        small.quantize(128, dither=Image.Dither.NONE).save(thumbnail, optimize=True)
        paths.append(thumbnail)
    return paths
