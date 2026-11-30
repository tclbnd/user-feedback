# pvakit

Demuxer for TechnoTrend MPEG-2 PVA (`.pva`) DVB broadcast recordings supporting
video streams (32-bit 90 kHz PTS, pre/post byte flags), audio streams (embedded
MPEG-2 PES headers with 33-bit PTS and multi-packet PES continuation), and
garbage-byte resynchronization. `pvainfo.py` prints one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `streams` | list of present stream summaries (`kind`, `bytes`, `crc32` over concatenated elementary payload bytes) |
| `frames` | total number of demuxed PVA media packets |
| `resync_bytes` | total non-sync garbage bytes skipped before or between valid PVA packets |
| `duration` | span `(max_pts - min_pts) / 90000.0` rounded to 6 decimals (`0.0` if fewer than 2 timestamps) |
| `packets` | list of per-packet dicts (`stream`, `counter`, `pts`, `size`, `crc32`, plus `pre_bytes`/`post_bytes` for video and `pes_sid`/`continue_pes`/`recovered` for audio) |

Video packets expose the 32-bit 90 kHz PTS from the payload prefix (when the
`0x10` flag is set) and the `pre_bytes`/`post_bytes` stuffing counts packed in
the flags nibble.  Audio packets expose the embedded MPEG-2 PES stream: a
33-bit PTS decoded from the PES header, the PES stream id (`pes_sid`),
`continue_pes` for PVA fragments that continue a PES packet across packet
boundaries (state is kept per audio stream and survives interleaved video
packets), and `recovered` for damaged PES-start packets that were skipped
while re-synchronising.

## Layout

- `pvakit/pva.py` – PVA sync, video PTS, audio PES header/continuation, and resync demuxer
- `pvainfo.py` – command line

## Running

    python3 -B pvainfo.py examples/video_pts.pva examples/av_pes_split.pva
    python3 -m unittest discover -s tests
