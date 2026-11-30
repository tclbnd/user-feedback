# seadkit

Electronic Arts `ADPCM_IMA_EA_SEAD` audio decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_IMA_EA_SEAD` (`libavcodec/adpcm.c`).

## Container Framing (`.sead`)

16-byte little-endian header followed by a packet table:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"SEADADPC"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `reserved` (must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Immediately following the header are `packet_count` non-empty packets, each prefixed with a little-endian `u32` byte length followed by that many raw headerless FFmpeg `AV_CODEC_ID_ADPCM_IMA_EA_SEAD` bytes, with no trailing bytes after the final packet. Decoded PCM samples are interleaved frame-by-frame (`[L0, R0, ...]` for stereo).

## Output

`seadkit.sead.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero reserved bytes, empty packets, truncated packet payloads, or trailing bytes raise `SeadError`.

## Layout

- `seadkit/sead.py` — `SEADADPC` container parser and `ADPCM_IMA_EA_SEAD` decoder
- `seadinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.sead` files
- `tests/` — unit tests

## Running

```
python3 seadinfo.py examples/sead_mono.sead examples/sead_stereo.sead
python3 -m unittest discover -s tests
```
