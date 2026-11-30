# lxfkit

Demuxer for Leitch/Harris LXF (`.lxf`) broadcast server streams supporting v0
and v1 packet headers, 32-bit word zero-sum header checksums, 120-byte main
header metadata, VBI/metadata pre-skip on video packets, bitmask multi-track
PCM audio packets (16/20/24/32-bit, NTSC/PAL detection), and `LEITCH\0\0`
resynchronization. `lxfinfo.py` prints one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `version`, `record_date`, `expire_date`, `duration`, `resync_bytes` | parsed LXF header fields (`YYYY-MM-DD` dates, `duration` in seconds from header frame count and detected PAL/NTSC rate) |
| `streams` | `[video_stream, audio_stream]` summaries (`kind`, `bytes`, `crc32`, plus codec/bitrate/standard or sample_rate/channels/bits) |
| `frames` | total video frames demuxed |
| `packets` | list of video (`stream`, `dts`, `keyframe`, `pic_type`, `size`, `crc32`) and audio (`stream`, `bits`, `active_channels`, `samples`, `size`, `crc32`) packets |

## Layout

- `lxfkit/lxf.py` – LXF sync, checksum, v0/v1 header, video, and audio demuxer
- `lxfinfo.py` – command line

## Running

    python3 -B lxfinfo.py examples/pal_v1.lxf examples/ntsc_v0_vbi.lxf
    python3 -m unittest discover -s tests
