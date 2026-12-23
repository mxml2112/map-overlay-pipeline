"""Rendering the tile pyramid.

Each tile is produced by **inverse mapping**: for every pixel of the tile we
ask "which source pixel lands here?" and sample the source there. The chain
is

    tile pixel -> Web Mercator metres -> source pixel

and both steps are affine, so they collapse into six numbers that Pillow's
``Image.transform`` applies in C. Rotation costs nothing extra: it is
already inside the georeference.

Two details keep the result sharp and light:

* **Zoom range from the data.** The deepest zoom is the one whose pixels are
  about the size of a source pixel. Going deeper only enlarges the same
  pixels and multiplies the tile count by four per level.
* **A reduced copy for low zooms.** Sampling a 2000 px image straight into a
  60 px footprint skips most source pixels and aliases. The source is first
  averaged down by a power of two so the final resampling never shrinks by
  more than about 1.4x.
"""

from __future__ import annotations

import io
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

from PIL import Image

from . import geo
from .georef import GeoReference, GeoreferenceError
from .mbtiles import MBTiles, format_number

#: A tile pixel may cover up to 2**0.25 = 1.19 source pixels before the next
#: zoom is considered worth generating.
NATIVE_ZOOM_SLACK = 0.25
#: The overlay must be at least this many pixels on its longer side.
MIN_FOOTPRINT_PIXELS = 32


# --------------------------------------------------------------------------
# zoom selection
# --------------------------------------------------------------------------

def native_zoom_exact(georef: GeoReference) -> float:
    """Fractional zoom at which a tile pixel equals a source pixel."""
    return geo.zoom_for_resolution(min(georef.pixel_size))


def native_zoom(georef: GeoReference) -> int:
    """Deepest zoom worth rendering for this image.

    The first zoom whose pixels are no larger than about 1.19 source pixels.
    One zoom more would upsample by at least 1.68x: larger files, no detail.
    """
    zoom = math.ceil(native_zoom_exact(georef) - NATIVE_ZOOM_SLACK)
    return max(0, min(geo.MAX_ZOOM, zoom))


def default_min_zoom(georef: GeoReference, max_zoom: int,
                     min_pixels: int = MIN_FOOTPRINT_PIXELS) -> int:
    """Shallowest zoom at which the overlay is still ``min_pixels`` wide."""
    b = georef.bounds_metres()
    extent = max(b.max_x - b.min_x, b.max_y - b.min_y)
    zoom = math.ceil(math.log2(min_pixels * geo.INITIAL_RESOLUTION / extent) - 1e-9)
    return max(0, min(max_zoom, zoom))


def default_zoom_range(georef: GeoReference) -> tuple[int, int]:
    """``(min_zoom, max_zoom)`` chosen from the image itself."""
    top = native_zoom(georef)
    return default_min_zoom(georef, top), top


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

class SourcePyramid:
    """The source image plus box-averaged copies at 1/2, 1/4, 1/8 ...

    Pixels are held with premultiplied alpha so that interpolation at
    transparent edges does not drag in the colour of invisible pixels.
    """

    def __init__(self, image: Image.Image):
        base = image.convert("RGBA").convert("RGBa")
        self.size = base.size
        self._levels = {0: base}
        self.max_level = max(0, int(math.log2(min(base.size))))

    def level(self, k: int) -> tuple[int, Image.Image]:
        k = max(0, min(k, self.max_level))
        if k not in self._levels:
            self._levels[k] = self._levels[0].reduce(2 ** k)
        return k, self._levels[k]


def render_tile(pyramid: SourcePyramid, georef: GeoReference,
                zoom: int, x: int, y: int) -> Optional[Image.Image]:
    """Render one XYZ tile as RGBA, or ``None`` if nothing lands on it."""
    res = geo.resolution(zoom)
    bounds = geo.tile_bounds_metres(zoom, x, y)

    # Source pixels per tile pixel decides which reduced copy to sample.
    scale = res / min(georef.pixel_size)
    wanted = int(math.floor(math.log2(scale) + 0.5)) if scale > 1 else 0
    k, source = pyramid.level(wanted)
    shrink = 1.0 / (2 ** k)

    # Tile pixel (u, v) -> metres:  X = min_x + u*res,  Y = max_y - v*res
    # metres -> source pixel:       col = ia*X + ib*Y + ic  (same for row)
    # Substituting one into the other gives the six affine coefficients.
    ia, ib, ic, id_, ie, if_ = georef.inverse
    coefficients = (
        ia * res * shrink,
        -ib * res * shrink,
        (ia * bounds.min_x + ib * bounds.max_y + ic) * shrink,
        id_ * res * shrink,
        -ie * res * shrink,
        (id_ * bounds.min_x + ie * bounds.max_y + if_) * shrink,
    )
    tile = source.transform(
        (geo.TILE_SIZE, geo.TILE_SIZE),
        Image.Transform.AFFINE,
        coefficients,
        resample=Image.Resampling.BICUBIC,
    ).convert("RGBA")
    if tile.getchannel("A").getextrema()[1] == 0:
        return None
    return tile


def encode_png(tile: Image.Image, colors: Optional[int] = None) -> bytes:
    """PNG bytes for a tile.

    Fully opaque tiles drop the alpha channel. ``colors`` switches to a
    palette of that many colours, which typically halves the size of flat
    drawings at a small cost in gradients.
    """
    opaque = tile.getchannel("A").getextrema()[0] == 255
    if colors:
        if opaque:
            tile = tile.convert("RGB").quantize(
                colors, method=Image.Quantize.MEDIANCUT,
                dither=Image.Dither.NONE)
        else:
            tile = tile.quantize(colors, method=Image.Quantize.FASTOCTREE,
                                 dither=Image.Dither.NONE)
    elif opaque:
        tile = tile.convert("RGB")
    buffer = io.BytesIO()
    tile.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def iter_tiles(image: Image.Image, georef: GeoReference, min_zoom: int,
               max_zoom: int, colors: Optional[int] = None,
               ) -> Iterator[tuple[int, int, int, Optional[bytes]]]:
    """Yield ``(zoom, x, y, png)`` for every covering tile.

    ``png`` is ``None`` for tiles in the bounding range that turned out to
    be fully transparent (corners of a rotated footprint); callers skip them.
    """
    if image.size != (georef.width, georef.height):
        raise GeoreferenceError(
            f"the georeference is for a {georef.width}x{georef.height} image "
            f"but the image is {image.size[0]}x{image.size[1]}")
    pyramid = SourcePyramid(image)
    footprint = georef.bounds_metres()
    for zoom in range(min_zoom, max_zoom + 1):
        for x, y in geo.tiles_covering(footprint, zoom):
            tile = render_tile(pyramid, georef, zoom, x, y)
            yield zoom, x, y, (encode_png(tile, colors) if tile else None)


# --------------------------------------------------------------------------
# building an MBTiles file
# --------------------------------------------------------------------------

@dataclass
class BuildResult:
    path: Path
    min_zoom: int
    max_zoom: int
    native_zoom: int
    tiles_written: int = 0
    tiles_skipped: int = 0
    tile_bytes: int = 0
    per_zoom: dict = field(default_factory=dict)


def build_metadata(georef: GeoReference, min_zoom: int, max_zoom: int,
                   name: str, description: str = "",
                   attribution: str = "") -> dict[str, str]:
    """MBTiles 1.3 metadata for an overlay, plus a few ``overlay_*`` extras.

    The extras record how the tiles were made (rotation applied, native
    zoom, source size, exact footprint) so ``validate`` can later tell what
    happened without the original inputs.
    """
    bounds = georef.bounds_lonlat()
    lon, lat = georef.center_lonlat()
    center_zoom = max(min_zoom, max_zoom - 2)
    metadata = {
        "name": name,
        "format": "png",
        "type": "overlay",
        "version": "1",
        "description": description,
        "bounds": ",".join(format_number(v) for v in bounds),
        "center": f"{format_number(lon)},{format_number(lat)},{center_zoom}",
        "minzoom": str(min_zoom),
        "maxzoom": str(max_zoom),
        "overlay_rotation": format_number(round(georef.rotation_deg, 4)),
        "overlay_native_zoom": str(native_zoom(georef)),
        "overlay_source_size": f"{georef.width}x{georef.height}",
        "overlay_footprint": json.dumps(
            [[round(lo, 7), round(la, 7)] for lo, la in georef.corners_lonlat()]),
    }
    if attribution:
        metadata["attribution"] = attribution
    return metadata


def build_mbtiles(image, georef: GeoReference, out_path, *,
                  min_zoom: Optional[int] = None,
                  max_zoom: Optional[int] = None,
                  name: str = "overlay", description: str = "",
                  attribution: str = "", colors: Optional[int] = None,
                  progress: Optional[Callable[[int, int, int], None]] = None,
                  ) -> BuildResult:
    """Tile ``image`` (a path or a Pillow image) into an MBTiles file."""
    auto_min, auto_max = default_zoom_range(georef)
    max_zoom = auto_max if max_zoom is None else max_zoom
    min_zoom = min(auto_min, max_zoom) if min_zoom is None else min_zoom
    if not 0 <= min_zoom <= max_zoom <= geo.MAX_ZOOM:
        raise ValueError(
            f"invalid zoom range {min_zoom}-{max_zoom} (allowed 0-{geo.MAX_ZOOM})")

    opened = None
    if not isinstance(image, Image.Image):
        opened = image = Image.open(image)
    result = BuildResult(Path(out_path), min_zoom, max_zoom, native_zoom(georef))
    try:
        with MBTiles(out_path, "w") as target:
            for zoom, x, y, png in iter_tiles(image, georef, min_zoom, max_zoom, colors):
                if png is None:
                    result.tiles_skipped += 1
                    continue
                target.put_tile(zoom, x, y, png)
                result.tiles_written += 1
                result.tile_bytes += len(png)
                result.per_zoom[zoom] = result.per_zoom.get(zoom, 0) + 1
                if progress:
                    progress(zoom, x, y)
            target.set_metadata(build_metadata(
                georef, min_zoom, max_zoom, name, description, attribution))
    finally:
        if opened is not None:
            opened.close()
    return result
