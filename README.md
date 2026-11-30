# rgtckit

GPU `RGTC` (`BC4` / `BC5` / `ATI2`) 4×4 block texture decoder conforming to the Khronos OpenGL 4.6 RGTC specification.

## Container Format (`RGTCIMG0`)

20-byte little-endian header followed by row-major 4×4 blocks covering `width × height` pixels:

| Offset | Type | Field | Notes |
|---|---|---|---|
| `0..8` | `8B` | magic | Must be `b"RGTCIMG0"` |
| `8..12` | `u32` | `width` | Positive image width in pixels (arbitrary, not required to be a multiple of 4) |
| `12..16` | `u32` | `height` | Positive image height in pixels |
| `16..18` | `u16` | `format_code` | `1`=`BC4U`, `2`=`BC4S`, `3`=`BC5U`, `4`=`BC5S` |
| `18..20` | `u16` | `flags` | `0` = raw channels (`B=0` for BC5); `1` = BC5 tangent-space unit normal Z reconstruction (`BC5U`/`BC5S` only) |

Block payload starts at offset `20` (single-channel blocks for `BC4*`, Red then Green channel blocks for `BC5*`). Trailing bytes after the declared block grid are ignored; truncated payloads raise `RgtcError`.

## Output

`rgtckit.rgtc.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `format` | `"BC4U"`, `"BC4S"`, `"BC5U"`, or `"BC5S"` |
| `signed` | `True` for `BC4S`/`BC5S`, `False` otherwise |
| `width` | Image width in pixels |
| `height` | Image height in pixels |
| `blocks_x` | Horizontal 4×4 block count |
| `blocks_y` | Vertical 4×4 block count |
| `pixels` | Total output pixels (`width * height`) |
| `first_row` | First up to 8 pixels of row 0 (`int` for BC4, `[r, g, b]` for BC5) |
| `picture_crc32` | 8-char lowercase hex CRC-32 of rendered 8-bit output bytes (`uint8` grayscale for BC4, `RGB24` for BC5) |

Decoded signed normalized (`SNORM`) values in `[-1.0, 1.0]` are linearly mapped to unsigned 8-bit `[0, 255]` using standard nearest-integer rounding. When `flags == 1` on `BC5*`, the `B` channel stores the tangent-space unit normal Z component (`>= 0`) encoded in the same `[-1.0, 1.0]` to `[0, 255]` normal-map range as `R` and `G`.

Invalid headers, unknown format codes, unsupported flags, zero dimensions, or truncated block data raise `RgtcError`.

## Layout

- `rgtckit/rgtc.py` — RGTC block decoder
- `rgtcinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.rgtc` files
- `tests/` — unit tests

## Running

```
python3 rgtcinfo.py examples/grad_bc4u.rgtc examples/normal_bc5s.rgtc
python3 -m unittest discover -s tests
```
