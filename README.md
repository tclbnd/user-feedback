# vblekit

Frame check for VBLE (`.vble`) lossless YUV 4:2:0 video streams. `vbleinfo.py`
decodes each frame into planar YUV 4:2:0 (`Y` followed by `U` followed by `V`)
and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `VBLESEQ0` |
| 2 + 2 | width, height (even, ≥ 2, `u16` little-endian) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and raw VBLE packet |

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, `version` (`u32` header value or `null`), and `crc32` of concatenated `Y + U + V` planes |

## Layout

- `vblekit/vble.py` – VBLE bitstream and lossless plane decoder
- `vbleinfo.py` – command line

## Running

    python3 vbleinfo.py examples/grad_frame.vble examples/multi_clip.vble
    python3 -m unittest discover -s tests
