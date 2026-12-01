# aura2kit

Auravision `AURA2` (`AV_CODEC_ID_AURA2`) 4-bit custom delta-table YUV422 video decoder conforming to FFmpeg `libavcodec/aura.c`.

## Container Format (`.au2`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"AURA2PK0"` |
| 8 | 2 | `u16` | `width` (positive multiple of `4`) |
| 10 | 2 | `u16` | `height` (positive pixels) |
| 12 | 2 | `u16` | `flags` (reserved, must be `0`) |
| 14 | 2 | `u16` | `frame_count` (`> 0`) |

Following the header are `frame_count` frames, each prefixed with a little-endian `u32` byte length `pkt_size` and `pkt_size` raw `AURA2` frame bytes, with no trailing bytes after the last frame.

Each frame carries raw `AV_CODEC_ID_AURA2` frame data decoded to 4:2:2 YUV per FFmpeg `libavcodec/aura.c`, then converted to top-down `RGB24` using BT.601 integer coefficients:
`c = y - 16`, `d = u - 128`, `e = v - 128`,
`r = clip((298 * c + 409 * e + 128) >> 8)`,
`g = clip((298 * c - 100 * d - 208 * e + 128) >> 8)`,
`b = clip((298 * c + 516 * d + 128) >> 8)`.

## Output

`aura2kit.aura2.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width`, `height` | Frame dimensions in pixels |
| `frame_count` | Number of frames decoded |
| `frames` | Per-frame dicts `{index, width, height, crc32}` where `crc32` is the 8-char lowercase hex CRC-32 of that frame's top-down `RGB24` bytes |
| `crc32` | 8-char lowercase hex CRC-32 over the concatenation of all frames' `RGB24` bytes |

Invalid headers, non-zero `flags`, zero dimensions or frame counts, widths not divisible by 4, frame sizes not equal to `48 + width * height`, truncated streams, or trailing bytes raise `Aura2Error`.

## Layout

- `aura2kit/aura2.py` — `AURA2PK0` container parser and `AURA2` YUV422 decoder
- `aura2info.py` — CLI entry point printing JSON
- `examples/` — sample `.au2` clips
- `tests/` — unit tests

## Running

```
python3 aura2info.py examples/clip_4x3.au2 examples/clip_8x4.au2
python3 -m unittest discover -s tests
```
