"""Contact sheets: a picture of what is inside an MBTiles file.

For each zoom the stored tiles are laid out in their grid over a
checkerboard (so transparency is visible), with the tile boundaries drawn.
Used for the documentation and handy for eyeballing a build.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Optional, Sequence

from PIL import Image, ImageDraw, ImageFont

from . import geo
from .mbtiles import MBTiles

CELL = (400, 300)
PADDING = 24
CAPTION = 56
MAX_GRID = 12  # tiles per side shown for one zoom
BACKGROUND = (250, 250, 248)
INK = (40, 44, 52)


def _checkerboard(size: tuple[int, int], square: int = 16) -> Image.Image:
    board = Image.new("RGB", size, (236, 236, 236))
    draw = ImageDraw.Draw(board)
    for y in range(0, size[1], square):
        for x in range((y // square % 2) * square, size[0], 2 * square):
            draw.rectangle((x, y, x + square - 1, y + square - 1), fill=(214, 214, 214))
    return board


def zoom_mosaic(source: MBTiles, zoom: int) -> tuple[Image.Image, int]:
    """All tiles of one zoom in place, and how many there are."""
    tiles = source.tile_addresses(zoom)
    xs, ys = sorted({t[0] for t in tiles}), sorted({t[1] for t in tiles})
    x0, y0 = xs[0], ys[0]
    cols = min(xs[-1] - x0 + 1, MAX_GRID)
    rows = min(ys[-1] - y0 + 1, MAX_GRID)
    size = geo.TILE_SIZE
    mosaic = _checkerboard((cols * size, rows * size)).convert("RGBA")
    for x, y in tiles:
        if x - x0 >= cols or y - y0 >= rows:
            continue
        with Image.open(io.BytesIO(source.get_tile(zoom, x, y))) as tile:
            tile = tile.convert("RGBA")
            mosaic.alpha_composite(tile, ((x - x0) * size, (y - y0) * size))
    draw = ImageDraw.Draw(mosaic)
    width = max(1, max(mosaic.size) // 400)
    for i in range(cols + 1):
        draw.line([(min(i * size, mosaic.width - 1), 0),
                   (min(i * size, mosaic.width - 1), mosaic.height)],
                  fill=(214, 51, 108, 255), width=width)
    for j in range(rows + 1):
        draw.line([(0, min(j * size, mosaic.height - 1)),
                   (mosaic.width, min(j * size, mosaic.height - 1))],
                  fill=(214, 51, 108, 255), width=width)
    return mosaic.convert("RGB"), len(tiles)


def contact_sheet(mbtiles_path, out_path, zooms: Optional[Sequence[int]] = None,
                  columns: int = 3) -> Path:
    """Write a PNG with one panel per zoom level."""
    out_path = Path(out_path)
    with MBTiles(mbtiles_path) as source:
        available = [s["zoom"] for s in source.zoom_stats()]
        chosen = sorted(z for z in set(zooms or available) if z in available)
        if not chosen:
            raise ValueError("none of the requested zooms are in the file")
        panels = [(zoom, *zoom_mosaic(source, zoom)) for zoom in chosen]
        latitude = 0.0
        bounds = source.metadata().get("bounds", "")
        try:
            _, south, _, north = (float(v) for v in bounds.split(","))
            latitude = (south + north) / 2
        except ValueError:
            pass

    columns = min(columns, len(panels))
    rows = -(-len(panels) // columns)
    sheet = Image.new("RGB", (
        PADDING + columns * (CELL[0] + PADDING),
        PADDING + rows * (CELL[1] + CAPTION + PADDING)), BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    title_font, text_font = ImageFont.load_default(22), ImageFont.load_default(16)
    for index, (zoom, mosaic, count) in enumerate(panels):
        left = PADDING + (index % columns) * (CELL[0] + PADDING)
        top = PADDING + (index // columns) * (CELL[1] + CAPTION + PADDING)
        grid = f"{mosaic.width // geo.TILE_SIZE} x {mosaic.height // geo.TILE_SIZE}"
        mosaic.thumbnail(CELL, Image.Resampling.LANCZOS)
        sheet.paste(mosaic, (left + (CELL[0] - mosaic.width) // 2,
                             top + (CELL[1] - mosaic.height) // 2))
        draw.text((left, top + CELL[1] + 8), f"Zoom {zoom}", font=title_font, fill=INK)
        draw.text((left, top + CELL[1] + 34),
                  f"{count} tile{'s' if count != 1 else ''} in a {grid} grid, "
                  f"{geo.ground_resolution(latitude, zoom):.2f} m/px",
                  font=text_font, fill=(90, 94, 100))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, optimize=True)
    return out_path
