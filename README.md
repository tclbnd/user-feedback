# wnvkit

Frame check for Winnov WNV1 (`.wnv1`) capture streams. `wnvinfo.py` decodes
each packet into planar YUV 4:2:2 (`Y` followed by `U` followed by `V`) and
prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `WNV1SEQ0` |
| 2 + 2 | width (even, ≥ 2), height (`u16` little-endian) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and raw WNV1 packet |

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, and `crc32` of the concatenated Y, U, V planes (`w*h + (w/2)*h + (w/2)*h` bytes), lower-case hex |

A file whose header or framing cannot be read gets an `error` entry instead.

## Layout

- `wnvkit/wnv.py` – WNV1 VLC and YUV 4:2:2 decoder
- `wnvinfo.py` – command line

## Running

    python3 wnvinfo.py examples/cam_q6.wnv1 examples/cam_q5.wnv1
    python3 -m unittest discover -s tests
