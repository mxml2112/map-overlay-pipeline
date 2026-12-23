"""Shared fixtures: tiny synthetic images and georeferences.

Everything is generated in memory or in a temporary folder; the tests do
not depend on the files under ``examples/``.
"""

import io
import math
import sqlite3
from contextlib import closing

from PIL import Image

from overlay import geo
from overlay.georef import GeoReference

RED = (255, 0, 0)
GREEN = (0, 160, 0)
BLUE = (0, 0, 255)
LON, LAT = -30.0, -20.0


def marked_image(width=64, height=64, mark=16):
    """Blue image with a red block in the top-left corner and a green block
    in the bottom-right corner."""
    image = Image.new("RGB", (width, height), BLUE)
    image.paste(RED, (0, 0, mark, mark))
    image.paste(GREEN, (width - mark, height - mark, width, height))
    return image


def box_around(width, height, ground_pixel=0.5, lon=LON, lat=LAT):
    """``(west, south, east, north)`` of an image centred on a point, with
    square pixels of ``ground_pixel`` metres on the ground."""
    pixel = ground_pixel / math.cos(math.radians(lat))
    cx, cy = geo.lonlat_to_metres(lon, lat)
    west, south = geo.metres_to_lonlat(cx - width * pixel / 2, cy - height * pixel / 2)
    east, north = geo.metres_to_lonlat(cx + width * pixel / 2, cy + height * pixel / 2)
    return west, south, east, north


def small_georef(width=256, height=192, rotation=0.0, apply_rotation=True):
    return GeoReference.from_box(width, height, *box_around(width, height),
                                 rotation=rotation, apply_rotation=apply_rotation)


def kml_text(box, rotation=None, href="plan.png", namespace=True):
    west, south, east, north = box
    xmlns = ' xmlns="http://www.opengis.net/kml/2.2"' if namespace else ""
    rotation_tag = "" if rotation is None else f"<rotation>{rotation}</rotation>"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<kml{xmlns}><Document><GroundOverlay>
  <name>test</name>
  <Icon><href>{href}</href></Icon>
  <LatLonBox>
    <north>{north!r}</north><south>{south!r}</south>
    <east>{east!r}</east><west>{west!r}</west>{rotation_tag}
  </LatLonBox>
</GroundOverlay></Document></kml>
"""


def execute(path, statement, parameters=()):
    """Run one SQL statement directly on an MBTiles file."""
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute(statement, parameters)


def png_bytes(size=(256, 256), colour=(10, 20, 30, 255)):
    buffer = io.BytesIO()
    Image.new("RGBA", size, colour).save(buffer, "PNG")
    return buffer.getvalue()
