# cdxlkit

Commodore Amiga `CDXL` multimedia frame-stream demuxer and video decoder conforming to FFmpeg's `libavformat/cdxl.c` and `libavcodec/cdxl.c`.

## Input Format (`.cdxl`)

Standard contiguous Commodore CDXL chunk stream (one or more back-to-back CDXL chunks with no outer wrapper and no trailing partial bytes):

- Each chunk begins with the standard 32-byte big-endian CDXL header (`type`, `info`, `current_size`, `previous_size`, `frame_number`, `width`, `height`, `number_of_bitplanes`, `palette_size`, `audio_size`, `sample_rate`, `frame_rate`, and reserved bytes), followed by the palette, encoded video plane/pixel payload, interleaved audio bytes, and any chunk padding up to `current_size`.
- Video payloads decode according to the header's `type`, pixel format (`bitplanar`, `bitline`, or `chunky`), and encoding (`RGB` or `HAM`) per FFmpeg's `cdxl` decoder into row-major packed 24-bit `RGB24` frames (`[R, G, B]` per pixel).
- Audio payloads are validated against `current_size` and accounted for per frame according to the mono/stereo flag in `info`.

## Output

`cdxlkit.cdxl.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `frame_count` | Number of CDXL frames decoded |
| `width` | Width of the first frame in pixels |
| `height` | Height of the first frame in pixels |
| `audio_channels` | Audio channel count (`0` if all frames have zero audio bytes, otherwise `1` or `2`) |
| `total_audio_bytes` | Total audio byte length across all frames |
| `frames` | List of per-frame summaries, each with `frame_number`, `width`, `height`, `bpp`, `encoding` (`"RGB"` or `"HAM"`), `format` (`"bitplanar"`, `"bitline"`, or `"chunky"`), `audio_bytes`, `first_pixel` (`[R, G, B]`), and `crc32` (lowercase 8-digit hex CRC-32 of the frame's packed `RGB24` bytes) |
| `crc32` | Lowercase 8-digit hex CRC-32 of all decoded frames' packed `RGB24` bytes concatenated in order |

Empty inputs, truncated headers or chunks, unsupported `type` / `info` / encoding / `bpp` combinations, invalid palette sizes, out-of-range HAM palette indices, or chunks too small to hold header + palette + image + audio raise `CdxlError`.

## Layout

- `cdxlkit/cdxl.py` — `.cdxl` frame stream parser and RGB/bitplanar/bitline/HAM video decoder
- `cdxlinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.cdxl` streams
- `tests/` — unit tests

## Running

```
python3 cdxlinfo.py examples/chunky_single.cdxl examples/amiga_ham6_stream.cdxl
python3 -m unittest discover -s tests
```
