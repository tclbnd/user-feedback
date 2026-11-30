# rplkit

Demuxer for Escape / ARMovie RPL (`.rpl`) multimedia containers supporting the
21-line text header, fractional `fps` reduction, audio codec classification
(`pcm_s16le`, `pcm_u8`, `pcm_s8`, `pcm_vidc`, `adpcm_ima_acorn`,
`adpcm_ima_escape`), `last_chunk_index + 1` chunk catalog parsing, Escape 124
multi-frame chunk splitting, and cumulative bit-offset audio timestamps.
`rplinfo.py` prints one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `title`, `chunks`, `frames_per_chunk`, `frames`, `duration` | parsed movie metadata, true chunk count, video frame count, and max stream duration in seconds (rounded to 6 decimals) |
| `streams` | list of present video/audio stream dicts (`kind`, `codec`, `bytes`, `crc32`, plus video `width`/`height`/`bpp`/`fps` or audio `sample_rate`/`channels`/`bpp`/`bitrate`) |
| `packets` | demuxed packets in chunk order (`stream`, `chunk`, `pts`, `size`, `crc32`) |

## Layout

- `rplkit/rpl.py` – ARMovie RPL header, chunk catalog, Escape 124 splitter, and packet demuxer
- `rplinfo.py` – command line

## Running

    python3 -B rplinfo.py examples/escape130_video.rpl examples/escape124_av.rpl
    python3 -m unittest discover -s tests
