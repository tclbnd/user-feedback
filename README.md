# v210kit

Broadcast 10-bit 4:2:2 `v210` (`YUV422P10LE`) uncompressed video decoder.

## Container Framing (`.v210`)

16-byte little-endian header: `b"V210"` (4B), `fourcc` (4B ASCII, e.g. `"v210"`, `"C210"`, `"bxy2"`), `width` (u16), `height` (u16), `custom_stride` (i16: `0` auto, `>0` explicit byte stride, `<0` strideless), `num_frames` (u16). Followed by `num_frames` frames each prefixed with LE u32 `frame_size`.

## Output

`v210kit.v210.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `fourcc` | 4-character codec tag string |
| `width` / `height` | Frame dimensions in pixels |
| `frames` | Number of decoded frames |
| `strides` | Effective byte stride per frame (`0` for strideless mode) |
| `info_skipped` | Count of frames where a 64-byte `C210` `INFO` prefix was skipped |
| `first_y` | First up to 8 10-bit luma samples of frame 0 |
| `y_crc32` / `u_crc32` / `v_crc32` | Hex CRC-32 of concatenated LE `uint16` Y / U / V planes across all frames |
| `crc32` | Hex CRC-32 of `all_y + all_u + all_v` |

Invalid headers, unaligned custom strides, odd-width strideless frames, or truncated packets raise `V210Error`.

## Layout

- `v210kit/v210.py` — decoder implementation
- `v210info.py` — CLI entry point printing JSON
- `examples/` — sample `.v210` streams
- `tests/` — unit tests

## Running

```
python3 v210info.py examples/aligned_48.v210 examples/odd_tail_c210.v210
python3 -m unittest discover -s tests
```
