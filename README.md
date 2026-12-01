# cbd2kit

Cuberoot-Delta-Exact `CBD2_DPCM` audio decoder conforming to FFmpeg `AV_CODEC_ID_CBD2_DPCM` (`libavcodec/dpcm.c`).

## Container Framing (`.cbd2`)

16-byte little-endian header followed by a packet table:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"CBD2DPCM"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `reserved` (must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Immediately following the header are `packet_count` non-empty packets, each prefixed with a little-endian `u32` byte length followed by that many raw FFmpeg `AV_CODEC_ID_CBD2_DPCM` bytes, with no trailing bytes after the final packet. Stereo packets must have an even byte length so both channels stay aligned.

## Output

`cbd2kit.cbd2.parse(data: bytes) -> dict` returns:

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

Invalid headers, zero sample rate, unsupported channel counts, non-zero reserved bytes, empty packets, odd-sized stereo packets, truncated payloads, or trailing bytes raise `Cbd2Error`.

## Layout

- `cbd2kit/cbd2.py` — `CBD2DPCM` container parser and `CBD2_DPCM` decoder
- `cbd2info.py` — CLI entry point printing JSON
- `examples/` — sample `.cbd2` files
- `tests/` — unit tests

## Running

```
python3 cbd2info.py examples/cbd2_mono.cbd2 examples/cbd2_stereo.cbd2
python3 -m unittest discover -s tests
```
