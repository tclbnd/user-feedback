# earadpcmkit

Electronic Arts `ADPCM_EA_R1`, `ADPCM_EA_R2`, and `ADPCM_EA_R3` audio decoder conforming to FFmpeg `libavcodec/adpcm.c` (`AV_CODEC_ID_ADPCM_EA_R1`, `AV_CODEC_ID_ADPCM_EA_R2`, `AV_CODEC_ID_ADPCM_EA_R3`).

## Container Framing (`.ear`)

16-byte little-endian header followed by a packet table:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"EARADPCM"` |
| 8 | 1 | `u8` | `variant` (`1` = `r1`, `2` = `r2`, `3` = `r3`) |
| 9 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 10 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Each of the `packet_count` packets is stored as a little-endian `u32` byte length followed by that many raw FFmpeg `ADPCM_EA_R1`/`R2`/`R3` packet bytes, with no trailing bytes after the final packet. Decoded planar channel outputs are interleaved frame-by-frame (`[L0, R0, ...]` for stereo).

## Output

`earadpcmkit.earadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `variant` | Variant string (`"r1"`, `"r2"`, or `"r3"`) |
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, unsupported variants or channel counts, zero sample rate, invalid sample counts or channel offsets, truncated packets/subframes, or trailing bytes raise `EarAdpcmError`.

## Layout

- `earadpcmkit/earadpcm.py` — `EARADPCM` container parser and `ADPCM_EA_R1/R2/R3` decoder
- `earadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.ear` files
- `tests/` — unit tests

## Running

```
python3 earadpcminfo.py examples/ea_r1_mono.ear examples/ea_r2_stereo.ear
python3 -m unittest discover -s tests
```
