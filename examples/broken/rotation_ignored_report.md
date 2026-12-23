# Validation report: `examples/broken/rotation_ignored.mbtiles`

**Result: FAIL (1 error(s), 0 warning(s))**

| Property | Value |
| --- | --- |
| File size | 81.9 kB (81,920 bytes) |
| Name | Example Yard |
| Format | png |
| Type | overlay |
| Zoom range | 14-16 (metadata 14-16) |
| Tiles | 6 (55.3 kB of tile data) |
| Bounds, metadata | -30.0023899,-20.001572,-29.9976101,-19.9984279 |
| Bounds, tiles | -30.0036621,-20.0043223,-29.9926758,-19.9939985 |
| Center | -30,-20,14 |
| Rotation applied | 0 deg |
| Native zoom | 19 |
| Source image | 2000x1400 |

## Tiles per zoom

| Zoom | Tiles | Bytes | Average tile | X range | Y range (XYZ) | m/px |
| ---: | ---: | ---: | ---: | --- | --- | ---: |
| 14 | 1 | 5,161 | 5.2 kB | 6826-6826 | 9121-9121 | 8.9782 |
| 15 | 1 | 13,911 | 13.9 kB | 13653-13653 | 18242-18242 | 4.4892 |
| 16 | 4 | 36,199 | 9.0 kB | 27306-27307 | 36484-36485 | 2.2446 |

## Largest tiles

| Tile (z/x/y) | Size |
| --- | ---: |
| 16/27306/36485 | 22.4 kB |
| 15/13653/18242 | 13.9 kB |
| 16/27306/36484 | 7.5 kB |
| 14/6826/9121 | 5.2 kB |
| 16/27307/36485 | 4.5 kB |

## Findings

| Severity | Finding | What it means | Fix |
| --- | --- | --- | --- |
| error | `rotation-ignored` | The georeference rotates the image by 8.00 degrees but the tiles were rendered without it. The overlay is centred correctly yet features drift further off the base map towards the edges. | Apply the rotation when rendering: turn the box about its centre, counter-clockwise. With this tool, build without --ignore-rotation. |
