# argokit

Argonaut Games `ADPCM_ARGO` audio container parser and decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_ARGO`.

## Container Framing (`.argo`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"ARGOADPC"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of framed packets following the header) |

Each packet starts with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw `ADPCM_ARGO` bytes (no trailing bytes after the last packet). `pkt_size` must be a multiple of `17 * channels` bytes (each block decodes 32 PCM samples per channel). Empty packets (`pkt_size == 0`) are valid. Per-channel history persists across blocks and packets, decoding signed 16-bit interleaved PCM per FFmpeg `AV_CODEC_ID_ADPCM_ARGO`.

## Output

`argokit.argo.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets declared in the container |
| `blocks` | Total number of `ADPCM_ARGO` blocks decoded |
| `samples` | Total decoded PCM samples per channel (`blocks * 32`) |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero flags, misaligned or truncated packets, or trailing bytes raise `ArgoError`.

## Layout

- `argokit/argo.py` — `ARGOADPC` container parser and `ADPCM_ARGO` decoder
- `argoinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.argo` audio streams
- `tests/` — unit tests

## Running

```
python3 argoinfo.py examples/argo_mono.argo examples/argo_stereo.argo
python3 -m unittest discover -s tests
```
