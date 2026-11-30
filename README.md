# msadpcmkit

Microsoft ADPCM (`ADPCM_MS`) block audio decoder.

## Container Framing (`.msadpcm`)

20-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"MSADPCM0"` |
| 8 | 2 | `u16` | `channels` (`1` mono or `2` stereo) |
| 10 | 2 | `u16` | `block_align` (bytes per block, must be `>= 7 * channels`) |
| 12 | 4 | `u32` | `sample_rate` (Hz, must be `> 0`) |
| 16 | 4 | `u32` | `data_size` (payload length in bytes; total file length must equal `20 + data_size`) |

The `data_size`-byte payload contains consecutive `ADPCM_MS` blocks of size `block_align`. A trailing partial block is valid if it contains at least a full block header (`7 * channels` bytes) and is decoded over its available bytes; a trailing fragment shorter than `7 * channels` bytes is invalid.

## Output

`msadpcmkit.msadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `block_align` | Declared block size in bytes |
| `blocks` | Number of blocks decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, invalid channel count or sample rate, undersized `block_align`, out-of-range block predictors, truncated or oversized files, or truncated trailing block headers raise `MsAdpcmError`.

## Layout

- `msadpcmkit/msadpcm.py` — `ADPCM_MS` decoder implementation
- `msadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.msadpcm` audio files
- `tests/` — unit tests

## Running

```
python3 msadpcminfo.py examples/ms_mono.msadpcm examples/ms_stereo.msadpcm
python3 -m unittest discover -s tests
```
