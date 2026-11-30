# mwsckit

Frame check for MatchWare screen recordings (the `MWSC` codec of MatchWare's
screen-capture and e-learning tools). The rip tool stores the frames of one
recording as an `.mwsc` pack; `mwscinfo.py` decodes every frame the way the
MWSC codec does and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `MWSCPACK` |
| 2 + 2 | width, height (`u16` little-endian) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and the frame exactly as stored in the AVI |

Each frame is one zlib stream of run records: a 24-bit pixel (B, G, R) and a
run byte. A run byte of 1..254 repeats the pixel that many times. The two
special run values extend the encoding:

| run byte | record | meaning |
|---|---|---|
| 1..254 | `B G R run` | fill `run` pixels with the colour |
| 0 | `B G R 0x00` + u32 LE count | fill `count` pixels with the colour (runs longer than 254) |
| 255 | `c0 c1 c2 0xFF` | copy `c0 + c1*256 + c2*65536` pixels unchanged from the previous frame, at the same positions |

Pixels are written from the bottom row of the picture upwards; the CRC
picture flips the rows back to top-to-bottom order and swaps the stored
BGR bytes to RGB.

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per frame: `state` (`decoded`, or `error` when the codec rejects the frame); decoded frames also give `key` (whether the frame stands on its own, without copies from the previous frame) and `crc32` (lower-case hex) of the picture as RGB, three bytes per pixel, rows top to bottom |

A file that cannot be read at all gets an `error` entry instead.

## Layout

- `mwsckit/mwsc.py` – pack reader and run decoder
- `mwscinfo.py` – command line

## Running

    python3 mwscinfo.py examples/lesson.mwsc
    python3 -m unittest discover -s tests
