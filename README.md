# mspkit

Bitmap check for legacy Microsoft Paint (`.msp`) monochrome image files (v1
`DanM` raw and v2 `LinS` scanline-RLE). `mspinfo.py` validates the 32-byte
header, unpacks the 1-bit monochrome bitmap (1 = white `255`, 0 = black `0`),
and prints one JSON summary per file.

## File layout

32-byte little-endian header: 4-byte signature (`DanM` or `LinS`), width and
height (`u16` each), x/y aspect ratios (`u16` each), six `u16` printer fields,
a `u16` header checksum, and 6 padding bytes. The checksum is the XOR of the
first twelve `u16` words (signature through printer fields); a mismatched
checksum, unknown signature, zero width/height, or oversized dimensions are
all rejected.

In v1 (`DanM`), the header is followed directly by `height` packed rows of
`ceil(width / 8)` bytes. In v2 (`LinS`), the header is followed by `height`
little-endian `u16` row byte counts and then the compressed scanlines. The
sum of the row counts must not exceed the remaining compressed-stream length.

### v2 scanline RLE

Each scanline is decoded independently from its length-table entry, so a run
can never cross a row boundary. Inside a row the control bytes are:

| control | meaning |
|---|---|
| `0x00` | end of scanline (no bytes may follow it inside the row) |
| `0x01..0x7F` | literal run: copy the next `n + 1` bytes verbatim |
| `0x80..0xFF` | repeat run: emit the next byte `257 - n` times (2..129) |

A scanline shorter than `ceil(width / 8)` bytes is zero-padded (black) to the
row stride. A literal run overrunning its segment, a repeat run missing its
value byte, a run overflowing the row stride, or a truncated length table /
compressed stream all raise an error.

## Pixel bit order

Bits are stored **MSB-first**: bit 7 of packed byte `k` is the leftmost pixel
of that byte group and bit 0 the rightmost. A set bit maps to white (`255`),
a clear bit to black (`0`). The unused padding bits in the final byte of a
non-byte-aligned row are ignored.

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
- `tests/` – unit tests (header validation, v1/v2 decoding, RLE errors, CLI)

## Running

    python3 mspinfo.py examples/icon_v1.msp examples/banner_v2.msp
    python3 -m unittest discover -s tests
