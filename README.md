# pvakit

Demuxer for TechnoTrend MPEG-2 PVA (`.pva`) DVB broadcast recordings supporting
video streams (32-bit 90 kHz PTS, pre/post byte flags), audio streams (embedded
MPEG-2 PES headers with 33-bit PTS and multi-packet PES continuation), and
garbage-byte resynchronization. `pvainfo.py` prints one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `streams` | list of present stream summaries (`kind`, `bytes`, `crc32` over concatenated elementary payload bytes — video PTS prefixes, video stuffing and audio PES headers are excluded) |
| `frames` | total number of demuxed PVA media packets |
| `resync_bytes` | total non-sync garbage bytes skipped before or between valid PVA packets |
| `resync_events` | number of separate garbage runs that required a resync |
| `duration` | span `(max_pts - min_pts) / 90000.0` rounded to 6 decimals across all streams (`0.0` if fewer than 2 timestamps) |
| `packets` | list of per-packet dicts (`stream`, `counter`, `pts`, `size`, `crc32`, plus `pre_bytes`/`post_bytes` for video) |

### Video packets

When flag `0x10` is set the payload starts with a 4-byte big-endian 32-bit,
90 kHz PTS exposed as `pts` and counted as `pre_bytes` (it is not part of the
elementary stream). Trailing `0xFF` MPEG stuffing is reported as
`post_bytes` and likewise kept out of the stream CRC.

### Audio packets (embedded MPEG-2 PES)

Audio PVA payloads are MPEG-2 PES packets. Each packet dict additionally
carries `pes_start`, `continue_pes`, `pes_complete`, `pes_packets` and
`corrupted`. The 5-byte 33-bit, 90 kHz PES PTS is decoded with marker-bit
validation; a PES spanning several PVA packets is reassembled even when video
packets are interleaved, with the PTS inherited by every continuation. A PES
finishes when its declared `PES_packet_length` is reached, when the next PES
start code arrives, or at EOF (the start packet then keeps
`pes_complete=false`). Corrupted start packets and orphan continuations are
flagged `corrupted` with an `error` reason, dropped from the elementary
stream, and never abort the demux.

## Layout

- `pvakit/pva.py` – PVA sync, video PTS, audio PES header/continuation, and resync demuxer
- `pvainfo.py` – command line

## Running

    python3 -B pvainfo.py examples/video_pts.pva examples/av_pes_split.pva
    python3 -m unittest discover -s tests
