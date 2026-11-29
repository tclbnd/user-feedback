# ultikit

Frame check for IBM Ultimotion (`.ulti`) OS/2 video streams. `ultiinfo.py`
decodes each packet onto a persistent planar YUV 4:1:0 frame buffer (plane 0:
`w*h` luma, plane 1 & plane 2: `(w/4)*(h/4)` chroma each) and prints one JSON
summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `ULTISEQ0` |
| 2 + 2 | width, height (`u16` little-endian, multiples of 8, ≥ 8) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and raw ULTI packet |

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, and `crc32` of concatenated plane 0 + plane 1 + plane 2 (lower-case hex) |

## Layout

- `ultikit/codebook.py` – 4096-entry luma codebook
- `ultikit/ulti.py` – Ultimotion block decoder
- `ultiinfo.py` – command line

## Running

    python3 ultiinfo.py examples/os2_blocks.ulti examples/os2_grad.ulti
    python3 -m unittest discover -s tests
