# dhavkit

Dahua DHAV (`.dav`) surveillance media stream demuxer strictly conforming to FFmpeg `libavformat/dhav.c`.

## Output

`dhavkit.dhav.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `has_dahua_header` | Whether the file begins with the leading `DAHUA` file header block |
| `streams` | List of initialized stream types in order of appearance (`"video"`, `"audio"`) |
| `width` / `height` | Video frame dimensions in pixels (`0` if no video stream) |
| `video_codec` | Video codec name (`"mpeg4"`, `"mjpeg"`, `"h264"`, `"hevc"`, or `""` if absent) |
| `frame_rate` | Video frame rate declared in frame extensions (`0` if absent) |
| `audio_codec` | Audio codec name (`"pcm_s8"`, `"pcm_s16le"`, `"pcm_mulaw"`, `"pcm_alaw"`, `"aac"`, `"mp2"`, `"mp3"`, `"adpcm_ms"`, or `""` if absent) |
| `audio_channels` | Audio channel count (`0` if no audio stream) |
| `sample_rate` | Audio sample rate in Hz (`0` if no audio stream) |
| `frames` | Number of emitted video frames |
| `key_frames` | Number of emitted video keyframes |
| `p_frames` | Number of emitted predictive video frames |
| `dropped_leading_p_frames` | Number of predictive video frames discarded before the first keyframe |
| `skipped_f1_frames` | Number of auxiliary skipped frames encountered |
| `audio_packets` | Number of emitted audio packets |
| `resync_bytes` | Total non-sync bytes skipped while synchronizing frame headers |
| `video_pts_list` | List of integer millisecond PTS values for emitted video frames |
| `audio_pts_list` | List of integer millisecond PTS values for emitted audio packets |
| `video_bytes` | Total byte count of emitted video payloads |
| `audio_bytes` | Total byte count of emitted audio payloads |
| `video_crc32` | Lowercase 8-digit hex CRC-32 of concatenated video payloads |
| `audio_crc32` | Lowercase 8-digit hex CRC-32 of concatenated audio payloads |

Truncated headers or frames, missing or mismatched trailing footers, malformed extension headers, files containing no valid frames, or non-bytes input raise `DhavError`.

## Layout

- `dhavkit/dhav.py` — DHAV stream demuxer
- `dhavinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.dav` streams
- `tests/` — unit tests

## Running

```
python3 dhavinfo.py examples/camera_av.dav examples/dahua_hd.dav
python3 -m unittest discover -s tests
```
