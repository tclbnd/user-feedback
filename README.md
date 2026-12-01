# iv2kit

Frame check for Intel Indeo 2 / RT21 (`.iv2`) video streams. `iv2info.py`
decodes each packet onto a persistent planar YUV 4:1:0 buffer (`Y`, then `U`,
then `V`) and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `IR2VID00` |
| 2 + 2 | width (multiple of 8, ≥ 8), height (multiple of 4, ≥ 8) (`u16` little-endian) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and raw Indeo 2 packet (48-byte header + LE VLC bitstream) |

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, `kind` (`"intra"`, `"inter"`, or `null`), and `crc32` of concatenated `Y + U + V` planes |

## Layout

- `iv2kit/tables.py` – Indeo 2 VLC table and 4 delta lookup tables
- `iv2kit/iv2.py` – Indeo 2 plane and frame decoder
- `iv2info.py` – command line

## Running

    python3 iv2info.py examples/key_clip.iv2 examples/delta_clip.iv2
    python3 -m unittest discover -s tests
