# radadpcmkit

RAD Game Tools `ADPCM_IMA_RAD` audio decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_IMA_RAD` (`libavcodec/adpcm.c`).

## Container Framing (`.rad`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"RADADPCM"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `reserved` (must be `0`) |
| 12 | 2 | `u16` | `block_align` (bytes per block; `> 4 * channels` and `(block_align - 4 * channels)` divisible by `channels`) |
| 14 | 2 | `u16` | `block_count` (number of fixed-size `ADPCM_IMA_RAD` blocks) |

Immediately following the header are `block_count` consecutive `block_align`-byte `ADPCM_IMA_RAD` blocks with no trailing bytes. Each block starts with a `4 * channels`-byte per-channel header followed by interleaved ADPCM data decoded per FFmpeg `AV_CODEC_ID_ADPCM_IMA_RAD`.

## Output

`radadpcmkit.radadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `block_align` | Block byte length from the header |
| `blocks` | Number of blocks decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero reserved byte, invalid `block_align`, out-of-range step indices, truncated blocks, or trailing bytes raise `RadAdpcmError`.

## Layout

- `radadpcmkit/radadpcm.py` — `RADADPCM` container parser and `ADPCM_IMA_RAD` decoder
- `radadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.rad` files
- `tests/` — unit tests

## Running

```
python3 radadpcminfo.py examples/rad_mono.rad examples/rad_stereo.rad
python3 -m unittest discover -s tests
```
