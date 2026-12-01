# mtafkit

Konami `ADPCM_MTAF` audio container parser and decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_MTAF`.

## Container Framing (`.mtafa`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"MTAFSTRM"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (even channel count supported by `ADPCM_MTAF`: `2`, `4`, `6`, or `8`) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of framed packets following the header) |

Each packet begins with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw `ADPCM_MTAF` packet bytes (no trailing bytes after the last packet). For each packet, `pkt_size` must hold the per-channel-pair 16-byte block headers (`16 * (channels // 2)` bytes) plus an even number of nibbles per channel (`(pkt_size - 16 * (channels // 2)) % channels == 0`). Decoded channel planes are interleaved into signed 16-bit PCM frames per FFmpeg `AV_CODEC_ID_ADPCM_MTAF`.

## Output

`mtafkit.mtaf.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`2`, `4`, `6`, or `8`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets declared in the container |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero flags, misaligned or truncated packets, or trailing bytes raise `MtafError`.

## Layout

- `mtafkit/mtaf.py` — `MTAFSTRM` container parser and Konami `ADPCM_MTAF` decoder
- `mtafinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.mtafa` audio streams
- `tests/` — unit tests

## Running

```
python3 mtafinfo.py examples/mtaf_stereo.mtafa examples/mtaf_quad.mtafa
python3 -m unittest discover -s tests
```
