# sctkit

Scitex HandShake Continuous Tone (`Scitex CT`, `.sct`) prepress multi-channel raster image decoder conforming to the Scitex CT specification and ImageMagick `coders/sct.c`.

## File Format (`.sct`)

Uncompressed raster format with a fixed 2048-byte header (1024-byte control block + 1024-byte parameter block) followed by scanline-interleaved channel planes conforming to the Scitex CT specification and ImageMagick `coders/sct.c`. Output pixels are rendered to top-down 8-bit `RGB24` (`CMYK` separations converted via Scitex inverted ink density rules, `RGB` mapped directly, and single-channel grayscale expanded to `[V, V, V]`). Optional trailing sector padding after the final scanline is tolerated; truncated planes raise `SctError`.

## Output

`sctkit.sct.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `comment` | Trimmed 80-byte control block job/comment string |
| `units` | `"mm"` or `"inch"` |
| `colorspace` | `"cmyk"`, `"rgb"`, or `"gray"` |
| `separations` | Active channel count (`1`, `3`, or `4`) |
| `separations_mask` | Big-endian 16-bit separation bitmask |
| `width`, `height` | Pixel dimensions |
| `resolution_x`, `resolution_y` | Pixels per physical unit (`width / phys_width`, `height / phys_height`), rounded to 4 decimals |
| `pixels` | Total output pixels (`width * height`) |
| `first_row` | First up to 8 pixels of row 0 as `[r, g, b]` lists |
| `picture_crc32` | Lowercase 8-digit hex CRC-32 of rendered top-down `RGB24` bytes |

Headers shorter than 2048 bytes, non-`CT` file types, invalid units, unsupported separation counts or mismatched masks, non-positive/malformed ASCII dimensions, or truncated scanline planes raise `SctError`.

## Layout

- `sctkit/sct.py` — Scitex CT header parser and planar CMYK/RGB/Gray decoder
- `sctinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.sct` files
- `tests/` — unit tests

## Running

```
python3 sctinfo.py examples/proof_cmyk.sct examples/scan_rgb.sct
python3 -m unittest discover -s tests
```
