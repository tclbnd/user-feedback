# vcrkit

Frame check for ATI VCR1 (`.vcr1`) capture streams. `vcrinfo.py` decodes each
packet into planar YUV 4:1:0 (`Y`, `U`, `V`) and prints one JSON summary per
file.

## File layout

| bytes | content |
|---|---|
| 8 | `VCR1SEQ0` |
| 2 + 2 | width (multiple of 8), height (multiple of 4), `u16` little-endian |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and raw ATI VCR1 packet |

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, and `crc32` of the concatenated Y, U, V planes (`w*h + (w/4)*(h/4) + (w/4)*(h/4)` bytes), lower-case hex |

A file whose header or framing cannot be read gets an `error` entry instead.

## Layout

- `vcrkit/vcr.py` – ATI VCR1 frame decoder
- `vcrinfo.py` – command line

## Running

    python3 vcrinfo.py examples/capture.vcr1 examples/stripes.vcr1
    python3 -m unittest discover -s tests
