# vixlkit

Frame check for Miro VideoXL (`.vixl`) video streams. `vixlinfo.py` decodes
each packet into planar YUV 4:1:1 (`Y`, `U`, `V`) and prints one JSON summary
per file.

## File layout

| bytes | content |
|---|---|
| 8 | `VIXLSEQ0` |
| 2 + 2 | width (multiple of 4), height (`u16` little-endian) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and VideoXL packet |

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, and `crc32` of the concatenated Y, U, V planes (`w*h + (w/4)*h + (w/4)*h` bytes), lower-case hex |

A file whose header or framing cannot be read gets an `error` entry instead.

## Layout

- `vixlkit/vixl.py` – VideoXL word-unpacker and YUV 4:1:1 decoder
- `vixlinfo.py` – command line

## Running

    python3 vixlinfo.py examples/bars.vixl examples/motion.vixl
    python3 -m unittest discover -s tests
