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

## Decoding notes

- **MACE 3:1** splits each byte into 3/2/3-bit codes (table stages 0, 1, 0)
  and expands them to three 16-bit samples.
- **MACE 6:1** treats each byte as two 4-bit nibbles; every nibble yields a
  real sample plus an interpolated midpoint, giving three samples per byte.
- The per-channel table index is an 11-bit register (masked `0x7FF` before each
  lookup) and every output sample is saturated to the signed 16-bit range.
- Stereo packets group the left-channel bytes first and the right-channel
  bytes second; an odd trailing byte is a left-channel remainder. The common
  frames are interleaved L/R and any extra real samples of the longer channel
  are appended at the tail rather than padded with silence.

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
