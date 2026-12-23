# Validation report: `examples/broken/swapped_latlon.mbtiles`

**Result: FAIL (1 error(s), 0 warning(s))**

| Property | Value |
| --- | --- |
| File size | 122.9 kB (122,880 bytes) |
| Name | Example Yard (deliberately broken: latitude and longitude swapped) |
| Format | png |
| Type | overlay |
| Zoom range | 13-16 (metadata 13-16) |
| Tiles | 9 (92.6 kB of tile data) |
| Bounds, metadata | -20.0019408,-30.0025561,-19.9980592,-29.9974439 |
| Bounds, tiles | -20.0061035,-30.0072739,-19.9951172,-29.9930023 |
| Center | -20,-30,14 |
| Rotation applied | 8 deg |
| Native zoom | 20 |
| Source image | 2000x1400 |

## Tiles per zoom

| Zoom | Tiles | Bytes | Average tile | X range | Y range (XYZ) | m/px |
| ---: | ---: | ---: | ---: | --- | --- | ---: |
| 13 | 1 | 2,098 | 2.1 kB | 3640-3640 | 4812-4812 | 16.5471 |
| 14 | 1 | 6,195 | 6.2 kB | 7281-7281 | 9624-9624 | 8.2743 |
| 15 | 2 | 19,275 | 9.6 kB | 14563-14563 | 19248-19249 | 4.1372 |
| 16 | 5 | 64,999 | 13.0 kB | 29126-29127 | 38496-38498 | 2.0686 |

## Largest tiles

| Tile (z/x/y) | Size |
| --- | ---: |
| 16/29127/38497 | 41.7 kB |
| 16/29126/38497 | 19.9 kB |
| 15/14563/19248 | 18.9 kB |
| 14/7281/9624 | 6.2 kB |
| 16/29127/38496 | 2.4 kB |

## Findings

| Severity | Finding | What it means | Fix |
| --- | --- | --- | --- |
| error | `georef-latlon-swapped` | The georeference stretches the pixels 2.51x in one direction, and reading the coordinates in the opposite order gives an undistorted image centred on longitude -30.00000, latitude -20.00000. Latitude and longitude are swapped, so the overlay is drawn in the wrong place. | Swap the coordinates: longitude is x (west/east), latitude is y (south/north). |
