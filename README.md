# mtvkit

Portable MP4 player MTV (`.mtv`) container demuxer and video frame unpacker.

## Output

`mtvkit.mtv.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `file_size` | Declared 32-bit file size from header |
| `declared_segments` | Declared segment count from header |
| `width` / `height` | Effective video frame dimensions in pixels |
| `bpp` | Effective video bits-per-pixel |
| `audio_bitrate_kbps` | Audio bitrate field from header |
| `audio_subsegments` | Audio subsegments per video frame |
| `video_fps` | Computed integer video frame rate |
| `frames` | Number of decoded video frames |
| `audio_chunks` | Total number of audio subchunks extracted |
| `audio_bytes` | Total extracted MP3 audio payload bytes |
| `first_pixel_rgb` | `[R, G, B]` of top-left pixel `(0, 0)` of frame 0 (`[]` if no frames) |
| `audio_crc32` | Hex CRC-32 of concatenated extracted MP3 audio payload bytes |
| `video_crc32` | Hex CRC-32 of concatenated top-down `RGB24` video frames |

5/6/5-bit channels expand to 8-bit via bit replication: `r = (r5 << 3) | (r5 >> 2)`, `g = (g6 << 2) | (g6 >> 4)`, `b = (b5 << 3) | (b5 >> 2)`. Invalid headers, missing/inconsistent dimensions, zero `audio_subsegments`, zero `video_fps`, or truncated segments raise `MtvError`.

## Layout

- `mtvkit/mtv.py` — demuxer implementation
- `mtvinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.mtv` clips
- `tests/` — unit tests

## Running

```
python3 mtvinfo.py examples/standard_clip.mtv examples/inferred_width.mtv
python3 -m unittest discover -s tests
```
