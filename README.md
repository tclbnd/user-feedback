# vimakit

LucasArts SMUSH VIMA variable-width IMA ADPCM (`ADPCM_VIMA`) audio decoder conforming to FFmpeg's `libavcodec/vima.c`.

## Container Framing (`.vima`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"VIMA0000"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of VIMA packets following the header) |

Each packet starts with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw LucasArts VIMA packet bytes (no trailing bytes after the last packet). Every packet is decoded independently per FFmpeg `AV_CODEC_ID_ADPCM_VIMA` (`libavcodec/vima.c`), and the channel count signaled in each packet header must match the container header's `channels`. Decoded packet frames are concatenated in order as interleaved signed 16-bit little-endian PCM.

## Output

`vimakit.vima.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets decoded |
| `samples` | Total decoded PCM samples per channel across all packets |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero flags, packet channel mismatches, malformed or truncated VIMA packets, or trailing bytes raise `VimaError`.

## Layout

- `vimakit/vima.py` — `VIMA0000` container parser and LucasArts `ADPCM_VIMA` decoder
- `vimainfo.py` — CLI entry point printing JSON
- `examples/` — sample `.vima` audio streams
- `tests/` — unit tests

## Running

```
python3 vimainfo.py examples/vima_mono.vima examples/vima_stereo.vima
python3 -m unittest discover -s tests
```
