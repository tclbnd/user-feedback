# rscckit

Frame check for innoHeim/Rsupport RSCC (`.rscc`) screen capture streams.
`rsccinfo.py` decodes tile updates onto a persistent top-down frame buffer
(`width * height * (bpp / 8)` bytes) and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `RSCCSEQ0` |
| 2 + 2 | width, height (`u16` little-endian, non-zero) |
| 1 | bits per pixel (`8`, `16`, `24`, or `32`) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its length (`u32` little-endian) and raw RSCC packet |

## Output

| field | meaning |
|---|---|
| `width`, `height`, `bpp` | header values |
| `frames` | one object per packet: `ok`, `emitted`, `keyframe`, `tiles`, and `crc32` (lower-case hex, or `null` when not emitted / failed) |

A file whose header or framing cannot be read gets an `error` entry instead.

## Layout

- `rscckit/rscc.py` – RSCC tile and deflate decoder
- `rsccinfo.py` – command line

## Running

    python3 rsccinfo.py examples/desktop_raw.rscc examples/desktop_tiles.rscc
    python3 -m unittest discover -s tests
