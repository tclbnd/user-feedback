# bonkkit

Bonk lossless and lossy predictive audio decoder producing interleaved `S16LE`
PCM. `bonkinfo.py` decodes `BONK` streams and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 4 | `BONK` |
| 17 | native Bonk extradata (`version: u8`, `total_samples: u32le` across all channels, `sample_rate: u32le`, `channels: u8`, `lossless: u8`, `mid_side: u8`, `n_taps: u16le`, `down_sampling: u8`, `samples_per_packet: u16le`) |
| | raw Bonk little-endian bitstream |

## Output

| field | meaning |
|---|---|
| `sample_rate`, `channels`, `lossless`, `mid_side` | header parameters |
| `packets` | number of Bonk packets decoded |
| `samples` | decoded sample frames per channel |
| `peak` | maximum absolute sample value across all channels |
| `crc32` | lower-case 8-hex-digit CRC-32 of interleaved `S16LE` PCM bytes (`L, R, L, R, ...` for stereo) |

## Layout

- `bonkkit/bonk.py` – Bonk adaptive bit-plane intlist, lattice predictor, and stereo decoder
- `bonkinfo.py` – command line

## Running

    python3 -B bonkinfo.py examples/mono_lossless.bonk examples/stereo_lossy_ms.bonk
    python3 -m unittest discover -s tests
