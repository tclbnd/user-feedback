# y41pkit

Brooktree 12-bit YUV 4:1:1 (`y41p` -> `YUV411P`) uncompressed video decoder.

## Container Framing (`.y41p`)

12-byte little-endian header: `b"Y41P"` (4B), `width` (u16), `height` (u16), `num_frames` (u16), `reserved` (u16: `0`). Followed by `num_frames` frames each prefixed with LE u32 `frame_size`.

## Output

`y41pkit.y41p.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width` / `height` | Active dimensions in pixels |
| `aligned_width` | Row width rounded up to a multiple of 8 pixels |
| `chroma_width` | Active chroma plane width `(width + 3) // 4` |
| `frames` | Number of decoded frames |
| `first_y` | First up to 8 luma samples of top row `(y=0)` of frame 0 |
| `y_crc32` / `u_crc32` / `v_crc32` | Hex CRC-32 of concatenated top-down 8-bit Y / U / V planes |
| `crc32` | Hex CRC-32 of `all_y + all_u + all_v` |

Invalid headers, non-zero reserved field, short frames, or trailing bytes raise `Y41pError`.

## Layout

- `y41pkit/y41p.py` — decoder implementation
- `y41pinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.y41p` streams
- `tests/` — unit tests

## Running

```
python3 y41pinfo.py examples/capture_16x4.y41p examples/odd_10x3.y41p
python3 -m unittest discover -s tests
```
