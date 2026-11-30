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

## Frame packets

Each packet is a flags byte, one reserved byte, then the compressed pixels:

| flags | meaning |
|---|---|
| bit 0 | `1` = key frame (replaces the picture), `0` = delta frame |
| bits 1-3 | compression: `0` = LZO1X (raw block), `1` = zlib |

The compressed data is a DIB style, **bottom-up** image whose rows are padded
to a multiple of **four bytes**. Rows are flipped, padding is discarded, and
delta frames are added to the previous picture **byte by byte modulo 256**.
Frames produced by older encoders with a different width alignment (tightly
packed rows, or no padding on the final row) are accepted as well.

## Output

| field | meaning |
|---|---|
| `width`, `height`, `bpp` | header values |
| `frames` | one object per packet: `ok`, `keyframe`, `mode` (`"lzo"`, `"zlib"`, or `null`), and `crc32` (lower-case hex) |

A file whose header or framing cannot be read gets an `error` entry instead.
A single damaged packet only marks that frame as not `ok`; the last good
picture is kept for the following delta frames.

## Layout

- `cscdkit/cscd.py` – CSCD frame and compression decoder
- `cscdinfo.py` – command line

## Running

    python3 cscdinfo.py examples/capture_zlib.cscd examples/capture_lzo.cscd
    python3 -m unittest discover -s tests
