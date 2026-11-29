# mspkit

Bitmap check for legacy Microsoft Paint (`.msp`) monochrome image files (v1
`DanM` raw and v2 `LinS` scanline-RLE). `mspinfo.py` validates the 32-byte
header, unpacks the 1-bit monochrome bitmap (1 = white `255`, 0 = black `0`),
and prints one JSON summary per file.

## File layout

32-byte little-endian header: 4-byte signature (`DanM` or `LinS`), width and
height (`u16` each), x/y aspect ratios (`u16` each), six `u16` printer fields,
a `u16` header checksum, and 6 padding bytes.

In v1 (`DanM`), the header is followed directly by `height` packed rows of
`ceil(width / 8)` bytes. In v2 (`LinS`), the header is followed by `height`
little-endian `u16` row byte counts and then the compressed scanlines.

## Output

| field | meaning |
|---|---|
| `version` | `1` for `DanM`, `2` for `LinS` |
| `width`, `height` | image size in pixels |
| `aspect` | `[x_aspect, y_aspect]` from header |
| `white` | number of white (`255`) pixels |
| `picture_crc32` | CRC-32 of the `width * height` unpacked bytes (`0` or `255`), rows top to bottom, lower-case hex |

A file that cannot be read gets an `error` entry instead.

## Layout

- `mspkit/msp.py` – header validator and v1/v2 bitmap decoder
- `mspinfo.py` – command line

## Running

    python3 mspinfo.py examples/icon_v1.msp examples/banner_v2.msp
    python3 -m unittest discover -s tests
