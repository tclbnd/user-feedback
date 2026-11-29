# cljrkit

Cirrus Logic AccuPak (`CLJR`) YUV411P video decoder.

## Container Framing (`.cljr`)

12-byte little-endian header: `b"CLJR"` (4B), `width` (u16), `height` (u16), `num_frames` (u16), `reserved` (u16: `0`). Followed by `num_frames` frames each prefixed with LE u32 `frame_size`.

## Output

`cljrkit.cljr.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width` / `height` | Frame dimensions in pixels |
| `chroma_width` | Chroma plane width `(width + 3) // 4` |
| `frames` | Number of decoded frames |
| `first_y` | First up to 8 luma samples of frame 0 |
| `y_crc32` / `u_crc32` / `v_crc32` | Hex CRC-32 of concatenated 8-bit Y / U / V planes across all frames |
| `crc32` | Hex CRC-32 of `all_y + all_u + all_v` |

Invalid headers, non-zero reserved field, short frames, or trailing bytes raise `CljrError`.

## Layout

- `cljrkit/cljr.py` — decoder implementation
- `cljrinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.cljr` streams
- `tests/` — unit tests

## Running

```
python3 cljrinfo.py examples/bars_8x4.cljr examples/odd_width_clip.cljr
python3 -m unittest discover -s tests
```
