# macekit

Decoder check for Apple MACE 3:1 and 6:1 (`.mace`) audio packs from classic
Macintosh games and QuickTime tracks. `maceinfo.py` decodes each packet into
interleaved signed 16-bit PCM samples and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `MACEAUD0` |
| 2 | sample rate (`u16` little-endian, non-zero) |
| 1 | channels (`1` mono or `2` stereo) |
| 1 | compression ratio (`3` for MACE3, `6` for MACE6) |
| 4 | packet count (`u32` little-endian) |
| | for each packet its length (`u32` little-endian) and raw MACE payload |

Channel state carries across packets. Stereo output is interleaved L/R.

## Output

| field | meaning |
|---|---|
| `rate`, `channels`, `ratio` | stream header fields |
| `samples` | total decoded 16-bit PCM samples across all channels |
| `peak` | maximum `abs(sample)` value |
| `head` | up to the first eight decoded samples |
| `last_sample` | final decoded sample value, or `null` when empty |
| `crc32` | CRC-32 of the interleaved signed 16-bit little-endian PCM bytes, lower-case hex |

A file that cannot be read gets an `error` entry instead.

## Layout

- `macekit/mace.py` – MACE3 and MACE6 decoder
- `maceinfo.py` – command line

## Running

    python3 maceinfo.py examples/voice_mace3.mace examples/sfx_mace6.mace
    python3 -m unittest discover -s tests
