# bpskit

Image decoder check for QuickTime Planar RGB / 8BPS (`.8bps`) images at 8, 24,
and 32 bpp. `bpsinfo.py` decodes all planar PackBits channels into the target
planar layout (`PAL8` 1 plane for 8bpp, `GBRP` 3 planes for 24bpp, `GBRAP` 4
planes for 32bpp) and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `8BPSIMG0` |
| 2 + 2 | width, height (`u16` little-endian, non-zero) |
| 1 | bits per pixel (`8`, `24`, or `32`) |
| | raw QuickTime 8BPS frame payload (big-endian `u16` per-line lengths followed by planar PackBits streams) |

## Output

| field | meaning |
|---|---|
| `width`, `height`, `bpp`, `planes` | image metadata |
| `plane_crcs` | lower-case hex CRC-32 of each decoded output plane in output layout order (`[0]` for 8bpp, `[G, B, R]` for 24bpp, `[G, B, R, A]` for 32bpp) |
| `picture_crc32` | lower-case hex CRC-32 of all output planes concatenated |

## Layout

- `bpskit/bps.py` – 8BPS planar RLE decoder
- `bpsinfo.py` – command line

## Running

    python3 bpsinfo.py examples/bars_24.8bps examples/wide_repeat.8bps
    python3 -m unittest discover -s tests
