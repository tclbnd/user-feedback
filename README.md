# flashsvkit

Adobe Flash Screen Video v1 (`FLASHSV`) tiled zlib screen codec decoder.

## Container Framing (`.fsv1`)

8-byte little-endian header: `b"FSV1"` (4B), `reserved` (u16: `0`), `num_packets` (u16). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len` carrying a raw Flash Screen Video v1 packet.

## Output

`flashsvkit.flashsv.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width` / `height` | Decoded video dimensions in pixels (`0` if no frames decoded) |
| `frames` | Number of decoded output frames (0-byte empty packets produce no frame) |
| `block_sizes` | List of `[block_width, block_height]` per decoded frame |
| `updated_blocks` / `skipped_blocks` | Total non-zero zlib blocks decoded and 0-byte unchanged blocks skipped |
| `first_pixel_bgr` | `[B, G, R]` of top-left pixel `(0, 0)` of frame 0 (`[]` if no frames) |
| `frame_crcs` | List of hex CRC-32 values for each frame's top-down `BGR24` buffer |
| `crc32` | Hex CRC-32 of all decoded frames' top-down `BGR24` buffers concatenated |

Invalid headers, dimension changes across frames, corrupted zlib blocks, or truncated packets raise `FlashsvError`.

## Layout

- `flashsvkit/flashsv.py` — decoder implementation
- `flashsvinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.fsv1` streams
- `tests/` — unit tests

## Running

```
python3 flashsvinfo.py examples/partial_tiles.fsv1 examples/delta_clip.fsv1
python3 -m unittest discover -s tests
```
