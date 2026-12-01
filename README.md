# dk4kit

Duck Corporation `ADPCM_IMA_DK4` block-headed IMA ADPCM audio decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_IMA_DK4` (`libavcodec/adpcm.c`).

## Container Format (`.dk4`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"DK4AUDIO"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 2 | `u16` | `block_align` (`0` = use full packet size; otherwise `>= 4 * channels`, capping decoded bytes per packet to `min(pkt_size, block_align)`) |
| 14 | 2 | `u16` | `block_count` (number of blocks following the header) |

Each block starts with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw `ADPCM_IMA_DK4` block bytes (no trailing bytes after the final block), decoded to interleaved signed 16-bit PCM per FFmpeg `AV_CODEC_ID_ADPCM_IMA_DK4`.

## Output

`dk4kit.dk4.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `block_align` | Declared block alignment from the header |
| `blocks` | Number of blocks declared in the container |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero flags, invalid `block_align`, blocks shorter than `4 * channels`, out-of-range signed 16-bit `step_index`, truncated blocks, or trailing bytes raise `Dk4Error`.

## Layout

- `dk4kit/dk4.py` — `DK4AUDIO` container parser and `ADPCM_IMA_DK4` decoder
- `dk4info.py` — CLI entry point printing JSON
- `examples/` — sample `.dk4` audio files
- `tests/` — unit tests

## Running

```
python3 dk4info.py examples/dk4_mono.dk4 examples/dk4_stereo.dk4
python3 -m unittest discover -s tests
```
