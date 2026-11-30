# isskit

Funcom `ISS` (`.iss`) container demuxer and `ADPCM_IMA_ISS` audio decoder conforming to FFmpeg `libavformat/iss.c` and `AV_CODEC_ID_ADPCM_IMA_ISS`.

## Container Overview

Native Funcom `.iss` stream:

- Space-delimited ASCII header of 10 tokens (`IMA_ADPCM_Sound`, `packet_size`, `file_id`, `out_size`, `stereo_flag`, `unknown1`, `rate_divisor`, `unknown2`, `version_id`, `data_size`) followed by a delimiter and packed `ADPCM_IMA_ISS` audio packets.
- Fixed-size packets of `packet_size` bytes carrying per-channel initial state headers followed by 4-bit IMA ADPCM payload bytes.

## Output

`isskit.iss.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `file_id` | File identifier token from the ASCII header |
| `version_id` | Version identifier token from the ASCII header |
| `channels` | Channel count (`1` mono or `2` stereo) |
| `sample_rate` | Sample rate in Hz derived from `44100` and `rate_divisor` |
| `packet_size` | Byte length of each `ADPCM_IMA_ISS` packet |
| `packets` | Number of packets decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid signatures, malformed or truncated ASCII headers, invalid stereo or divisor flags, out-of-range step indices, unaligned packet payloads, or payload length mismatches raise `IssError`.

## Layout

- `isskit/iss.py` — ISS container parser and `ADPCM_IMA_ISS` decoder
- `issinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.iss` files
- `tests/` — unit tests

## Running

```
python3 issinfo.py examples/mono_44k.iss examples/stereo_22k.iss
python3 -m unittest discover -s tests
```
