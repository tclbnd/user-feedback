# agmkit

AmuseGraphics `ADPCM_AGM` audio decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_AGM` (`libavcodec/adpcm.c`).

## Container Framing (`.agm`)

16-byte little-endian header followed by a packet table:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"AGMADPCM"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `reserved` (must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of `ADPCM_AGM` packets following the header) |

Each of the `packet_count` packets is stored as a little-endian `u32` byte length followed by that many raw FFmpeg `AV_CODEC_ID_ADPCM_AGM` packet bytes (`>= 4 * channels`), with no trailing bytes after the final packet.

## Output

`agmkit.agm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero reserved byte, undersized or truncated packets, or trailing bytes raise `AgmError`.

## Layout

- `agmkit/agm.py` — `AGMADPCM` container parser and `ADPCM_AGM` decoder
- `agminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.agm` files
- `tests/` — unit tests

## Running

```
python3 agminfo.py examples/agm_mono.agm examples/agm_stereo.agm
python3 -m unittest discover -s tests
```
