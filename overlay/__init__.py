"""Map Overlay Pipeline.

Turns a georeferenced picture of a site into Web Mercator map tiles packaged
as MBTiles, and checks the result for the usual placement mistakes.

Modules
-------
geo      Web Mercator maths (degrees, metres, pixels, tiles).
georef   Reading a georeference (JSON sidecar or KML GroundOverlay).
tiler    Rendering the tile pyramid by inverse mapping.
mbtiles  Reading and writing MBTiles 1.3, directory import and export.
inspect  ``inspect`` and ``validate`` reports.
preview  Contact sheets and thumbnails for documentation.
sample   The fictional "Example Yard" site plan used by the examples.
cli      Command line entry point (``python -m overlay``).
"""

__version__ = "1.0.0"
