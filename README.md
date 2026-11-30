# cscdkit

Frame check for CamStudio Lossless (`.cscd`) video streams. `cscdinfo.py`
decompresses each frame into a tightly packed top-down pixel buffer
(`width * height * (bpp / 8)` bytes) and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `CSCDSEQ0` |
| 2 + 2 | width, height (`u16` little-endian, non-zero) |
| 1 | bits per pixel (`16`, `24`, or `32`) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and raw CSCD packet |

## Output

| field | meaning |
|---|---|
| `width`, `height`, `bpp` | header values |
| `frames` | one object per packet: `ok`, `keyframe`, `mode` (`"lzo"`, `"zlib"`, or `null`), and `crc32` (lower-case hex) |

A file whose header or framing cannot be read gets an `error` entry instead.

## Layout

- `cscdkit/cscd.py` – CSCD frame and compression decoder
- `cscdinfo.py` – command line

## Running

    python3 cscdinfo.py examples/capture_zlib.cscd examples/capture_lzo.cscd
    python3 -m unittest discover -s tests
