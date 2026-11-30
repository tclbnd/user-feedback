# mtfkit

Capcom MT Framework IMA ADPCM (`ADPCM_IMA_MTF`) audio decoder conforming to FFmpeg's `AV_CODEC_ID_ADPCM_IMA_MTF`.

## Container Framing (`.mtfa`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"MTFADPCM"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Each packet starts with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw `ADPCM_IMA_MTF` bytes (no trailing bytes after the last packet). Stereo packets must have an even byte length. Decoder channel state persists continuously across all packets (including empty packets), decoding signed 16-bit interleaved PCM per FFmpeg `AV_CODEC_ID_ADPCM_IMA_MTF`.

## Output

`mtfkit.mtf.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets declared in the container |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero flags, odd-sized stereo packets, truncated packets, or trailing bytes raise `MtfError`.

## Layout

- `mtfkit/mtf.py` — `MTFADPCM` container parser and Capcom `ADPCM_IMA_MTF` decoder
- `mtfinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.mtfa` audio streams
- `tests/` — unit tests

## Running

```
python3 mtfinfo.py examples/mtf_mono.mtfa examples/mtf_stereo.mtfa
python3 -m unittest discover -s tests
```
