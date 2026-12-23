"""Reading and writing MBTiles 1.3 with nothing but ``sqlite3``.

An MBTiles file is a SQLite database with two tables:

* ``metadata (name text, value text)`` - key/value pairs. ``name`` and
  ``format`` are required; ``bounds``, ``center``, ``minzoom`` and
  ``maxzoom`` are recommended.
* ``tiles (zoom_level, tile_column, tile_row, tile_data)`` - one image per
  row, with a unique index on the first three columns.

``tile_row`` follows the **TMS** convention: row 0 is the southernmost row.
Web maps use **XYZ**, where row 0 is the northernmost. Every method of
:class:`MBTiles` speaks XYZ and flips on the way in and out; the ``*_raw``
methods expose the stored value for tools that need it.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Iterator, Mapping, Optional

from . import geo

SCHEMA = """
CREATE TABLE metadata (name text, value text);
CREATE UNIQUE INDEX metadata_name ON metadata (name);
CREATE TABLE tiles (
    zoom_level integer,
    tile_column integer,
    tile_row integer,
    tile_data blob
);
CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);
"""

#: Exports up to this size list their tiles in metadata.json.
MAX_LISTED_TILES = 5000

#: Extension of the tile files for each ``format`` metadata value.
EXTENSIONS = {"png": "png", "jpg": "jpg", "jpeg": "jpg", "webp": "webp"}


class MBTilesError(Exception):
    """The file is missing or is not a usable MBTiles database."""


def format_number(value: float) -> str:
    """Compact decimal text for metadata: 7 places, no trailing zeros."""
    text = f"{float(value):.7f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


class MBTiles:
    """A thin, explicit wrapper around one MBTiles file.

    Use ``mode="w"`` to create (an existing file is replaced) and the default
    ``mode="r"`` to read. Works as a context manager.
    """

    def __init__(self, path, mode: str = "r"):
        if mode not in ("r", "w"):
            raise ValueError("mode must be 'r' or 'w'")
        self.path = Path(path)
        self.mode = mode
        if mode == "w":
            if self.path.exists():
                self.path.unlink()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path)
            self._db.executescript(SCHEMA)
        else:
            if not self.path.is_file():
                raise MBTilesError(f"file not found: {self.path}")
            uri = self.path.resolve().as_uri() + "?mode=ro"
            self._db = sqlite3.connect(uri, uri=True)
            try:
                names = {row[0] for row in self._db.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
            except sqlite3.DatabaseError as exc:
                self._db.close()
                raise MBTilesError(
                    f"{self.path.name}: not a SQLite database ({exc})") from None
            if "tiles" not in names:
                self._db.close()
                raise MBTilesError(f"{self.path.name}: no 'tiles' table")
            self._has_metadata = "metadata" in names

    # ----------------------------------------------------------- lifecycle

    def close(self) -> None:
        if self.mode == "w":
            self._db.commit()
        self._db.close()

    def __enter__(self) -> "MBTiles":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------------------------------------------------------------- write

    def put_tile(self, zoom: int, x: int, y: int, data: bytes) -> None:
        """Store a tile addressed in XYZ; the row is flipped to TMS."""
        self.put_tile_raw(zoom, x, geo.flip_row(zoom, y), data)

    def put_tile_raw(self, zoom: int, column: int, row: int, data: bytes) -> None:
        """Store a tile with the row exactly as given (TMS expected)."""
        self._db.execute(
            "INSERT OR REPLACE INTO tiles VALUES (?, ?, ?, ?)",
            (zoom, column, row, sqlite3.Binary(data)),
        )

    def set_metadata(self, values: Mapping[str, object]) -> None:
        self._db.executemany(
            "INSERT OR REPLACE INTO metadata VALUES (?, ?)",
            [(str(k), str(v)) for k, v in values.items()],
        )

    # ----------------------------------------------------------------- read

    def metadata(self) -> dict[str, str]:
        if self.mode == "r" and not self._has_metadata:
            return {}
        return dict(self._db.execute("SELECT name, value FROM metadata"))

    def get_tile(self, zoom: int, x: int, y: int) -> Optional[bytes]:
        """Tile addressed in XYZ, or ``None``."""
        return self.get_tile_raw(zoom, x, geo.flip_row(zoom, y))

    def get_tile_raw(self, zoom: int, column: int, row: int) -> Optional[bytes]:
        found = self._db.execute(
            "SELECT tile_data FROM tiles WHERE zoom_level = ? AND "
            "tile_column = ? AND tile_row = ?", (zoom, column, row)).fetchone()
        return bytes(found[0]) if found else None

    def iter_tiles(self) -> Iterator[tuple[int, int, int, bytes]]:
        """Yield ``(zoom, x, y, data)`` with ``y`` in XYZ."""
        cursor = self._db.execute(
            "SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles "
            "ORDER BY zoom_level, tile_column, tile_row")
        for zoom, column, row, data in cursor:
            yield zoom, column, geo.flip_row(zoom, row), bytes(data)

    def tile_count(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]

    def zoom_stats(self) -> list[dict]:
        """One summary row per zoom; rows are the stored (TMS) values."""
        cursor = self._db.execute(
            "SELECT zoom_level, COUNT(*), SUM(LENGTH(tile_data)), "
            "MIN(tile_column), MAX(tile_column), MIN(tile_row), MAX(tile_row) "
            "FROM tiles GROUP BY zoom_level ORDER BY zoom_level")
        keys = ("zoom", "tiles", "bytes", "min_column", "max_column",
                "min_row", "max_row")
        return [dict(zip(keys, row)) for row in cursor]

    def largest_tiles(self, limit: int = 5) -> list[dict]:
        cursor = self._db.execute(
            "SELECT zoom_level, tile_column, tile_row, LENGTH(tile_data) "
            "FROM tiles ORDER BY LENGTH(tile_data) DESC, zoom_level, "
            "tile_column, tile_row LIMIT ?", (limit,))
        return [{"zoom": z, "x": x, "y": geo.flip_row(z, row), "bytes": size}
                for z, x, row, size in cursor]

    def tile_headers(self, length: int = 32) -> Iterator[tuple[int, int, int, bytes]]:
        """Yield ``(zoom, column, raw_row, first_bytes)`` for every tile."""
        cursor = self._db.execute(
            "SELECT zoom_level, tile_column, tile_row, SUBSTR(tile_data, 1, ?) "
            "FROM tiles ORDER BY zoom_level, tile_column, tile_row", (length,))
        for zoom, column, row, head in cursor:
            yield zoom, column, row, bytes(head)

    def tile_addresses(self, zoom: int) -> list[tuple[int, int]]:
        """``(x, y)`` in XYZ of every tile stored at a zoom."""
        cursor = self._db.execute(
            "SELECT tile_column, tile_row FROM tiles WHERE zoom_level = ?", (zoom,))
        return [(x, geo.flip_row(zoom, row)) for x, row in cursor]


# --------------------------------------------------------------------------
# directory export and import
# --------------------------------------------------------------------------

def viewer_metadata(metadata: Mapping[str, str]) -> dict:
    """The metadata a web viewer needs, with numbers parsed."""
    out: dict = {"name": metadata.get("name", "overlay")}
    for key in ("description", "attribution", "format"):
        if metadata.get(key):
            out[key] = metadata[key]
    try:
        out["bounds"] = [float(v) for v in metadata["bounds"].split(",")]
        out["minzoom"] = int(metadata["minzoom"])
        out["maxzoom"] = int(metadata["maxzoom"])
    except (KeyError, ValueError):
        raise MBTilesError(
            "bounds, minzoom and maxzoom metadata are needed to export; "
            "run validate to see what is missing") from None
    if metadata.get("center"):
        try:
            out["center"] = [float(v) for v in metadata["center"].split(",")]
        except ValueError:
            pass
    if metadata.get("overlay_footprint"):
        try:
            out["footprint"] = json.loads(metadata["overlay_footprint"])
        except ValueError:
            pass
    return out


def export_directory(mbtiles_path, out_dir) -> int:
    """Write every tile as ``out_dir/{z}/{x}/{y}.png`` (XYZ rows).

    Also writes ``metadata.json`` and ``metadata.js`` (name, bounds, zoom
    range, footprint and, for small sets, the list of tiles). The ``.js`` copy sets
    ``window.OVERLAY_METADATA`` so the static viewer works when opened
    straight from disk, where ``fetch`` of a local file is blocked.
    """
    out_dir = Path(out_dir)
    keys = []
    with MBTiles(mbtiles_path) as source:
        metadata = source.metadata()
        info = viewer_metadata(metadata)
        extension = EXTENSIONS.get(metadata.get("format", "png").lower(), "png")
        for zoom, x, y, data in source.iter_tiles():
            folder = out_dir / str(zoom) / str(x)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{y}.{extension}").write_bytes(data)
            keys.append(f"{zoom}/{x}/{y}")
    count = len(keys)
    if count <= MAX_LISTED_TILES:
        # Lets the viewer skip requests for tiles that were never stored.
        info["tiles"] = keys
    text = json.dumps(info, indent=2)
    (out_dir / "metadata.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    (out_dir / "metadata.js").write_text(
        "window.OVERLAY_METADATA = " + text + ";\n", encoding="utf-8", newline="\n")
    return count


def import_directory(tiles_dir, mbtiles_path, scheme: str = "xyz",
                     metadata: Optional[Mapping[str, object]] = None) -> int:
    """Pack a ``{z}/{x}/{y}.png`` directory into an MBTiles file.

    ``scheme`` says how the directory numbers its rows: ``xyz`` (top origin,
    the usual case) or ``tms`` (bottom origin). Getting this wrong is what
    produces an overlay mirrored north-south.
    """
    if scheme not in ("xyz", "tms"):
        raise ValueError("scheme must be 'xyz' or 'tms'")
    tiles_dir = Path(tiles_dir)
    if not tiles_dir.is_dir():
        raise MBTilesError(f"not a directory: {tiles_dir}")
    values: dict[str, object] = {}
    sidecar = tiles_dir / "metadata.json"
    if sidecar.is_file():
        info = json.loads(sidecar.read_text(encoding="utf-8"))
        for key in ("name", "description", "attribution", "minzoom", "maxzoom"):
            if key in info:
                values[key] = info[key]
        for key in ("bounds", "center"):
            if key in info:
                values[key] = ",".join(format_number(v) for v in info[key])
        if "footprint" in info:
            values["overlay_footprint"] = json.dumps(info["footprint"])

    count = 0
    cover: dict[int, list[int]] = {}
    extension = "png"
    with MBTiles(mbtiles_path, "w") as target:
        for z_dir in sorted(tiles_dir.iterdir(), key=lambda p: p.name):
            if not (z_dir.is_dir() and z_dir.name.isdigit()):
                continue
            zoom = int(z_dir.name)
            for x_dir in z_dir.iterdir():
                if not (x_dir.is_dir() and x_dir.name.isdigit()):
                    continue
                for tile in x_dir.iterdir():
                    if not tile.stem.isdigit() or tile.suffix[1:].lower() not in EXTENSIONS:
                        continue
                    extension = EXTENSIONS[tile.suffix[1:].lower()]
                    x, y = int(x_dir.name), int(tile.stem)
                    if scheme == "tms":
                        y = geo.flip_row(zoom, y)
                    target.put_tile(zoom, x, y, tile.read_bytes())
                    box = cover.setdefault(zoom, [x, y, x, y])
                    box[0], box[1] = min(box[0], x), min(box[1], y)
                    box[2], box[3] = max(box[2], x), max(box[3], y)
                    count += 1
        if not cover:
            raise MBTilesError(f"no tiles found under {tiles_dir}")
        top = max(cover)
        x0, y0, x1, y1 = cover[top]
        north_west = geo.tile_bounds_lonlat(top, x0, y0)
        south_east = geo.tile_bounds_lonlat(top, x1, y1)
        derived = {
            "name": os.path.basename(str(tiles_dir)) or "overlay",
            "format": extension,
            "type": "overlay",
            "version": "1",
            "minzoom": min(cover),
            "maxzoom": top,
            "bounds": ",".join(format_number(v) for v in (
                north_west.west, south_east.south, south_east.east, north_west.north)),
        }
        derived.update(values)
        derived.update(metadata or {})
        target.set_metadata(derived)
    return count
