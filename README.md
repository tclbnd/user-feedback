# eacskit

Electronic Arts `ADPCM_IMA_EA_EACS` audio decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_IMA_EA_EACS` (`libavcodec/adpcm.c`).

## Container Framing (`.eacs`)

16-byte little-endian header followed by a packet table:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"EACSADPC"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `reserved` (must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Immediately following the header are `packet_count` packets, each prefixed with a little-endian `u32` byte length followed by that many raw FFmpeg `AV_CODEC_ID_ADPCM_IMA_EA_EACS` packet bytes, with no trailing bytes after the final packet. Decoded PCM samples are interleaved frame-by-frame (`[L0, R0, ...]` for stereo).

## Output

`eacskit.eacs.parse(data: bytes) -> dict` returns:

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

Invalid headers, zero sample rate, unsupported channel counts, non-zero reserved bytes, undersized or truncated packets, invalid packet sample counts or initial decoder state fields, or trailing bytes raise `EacsError`.

## Layout

- `eacskit/eacs.py` — `EACSADPC` container parser and `ADPCM_IMA_EA_EACS` decoder
- `eacsinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.eacs` files
- `tests/` — unit tests

## Running

```
python3 eacsinfo.py examples/eacs_mono.eacs examples/eacs_stereo.eacs
python3 -m unittest discover -s tests
```
