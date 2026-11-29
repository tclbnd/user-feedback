# nuvkit

NuppelVideo and MythTV (`.nuv`) multimedia container demuxer.

## Output

`nuvkit.nuv.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `format` | `"nuppel"` or `"mythtv"` |
| `version` | Version string from the header |
| `pimode` | Interlace flag character (`"P"` or `"I"`) |
| `width` / `height` | Video dimensions (`0` if no video stream declared) |
| `aspect` / `fps` | Normalized aspect ratio and frame rate, rounded to 6 decimals |
| `video_fourcc` / `audio_fourcc` | Effective 4-char codec tags (`""` if stream absent) |
| `sample_rate` / `bits_per_sample` / `channels` | Effective audio parameters (`0` if audio stream absent) |
| `frames` / `video_keyframes` | Total video frames and video keyframes |
| `audio_frames` / `seek_frames` | Total audio frames and seek-point frames (`'R'`) |
| `extradata_bytes` / `extradata_crc32` | Total byte count and hex CRC-32 of RTJpeg `'D'`/`'R'` extradata payloads |
| `video_timecodes` | List of signed integer timecodes for demuxed video frames |
| `video_crc32` / `audio_crc32` | Hex CRC-32 of concatenated raw video / audio frame payloads (excluding 12-byte frame headers) |

Invalid headers, negative frame rates, invalid MythTV audio metadata, or truncated frames raise `NuvError`.

## Layout

- `nuvkit/nuv.py` — demuxer implementation
- `nuvinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.nuv` streams
- `tests/` — unit tests

## Running

```
python3 nuvinfo.py examples/mythtv_ext.nuv examples/nuppel_rtjpeg.nuv
python3 -m unittest discover -s tests
```
