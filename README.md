# sdx2kit

3DO Squareroot-Delta-Exact 8-bit DPCM (`SDX2`) audio decoder.

## Container Framing (`.sdx2`)

20-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"SDX2AUD0"` |
| 8 | 2 | `u16` | `channels` (`1` mono or `2` stereo) |
| 10 | 2 | `u16` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `sample_rate` (Hz, must be `> 0`) |
| 16 | 4 | `u32` | `packet_count` (number of packets following the header) |

Each packet starts with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw SDX2 bytes (no trailing bytes after the last packet). In 3DO SDX2 streams, each byte packs a signed 7-bit magnitude in bits 7..1 and a 1-bit accumulation mode flag in bit 0. Stereo packets carry interleaved channel bytes and must have an even byte length.

## Output

`sdx2kit.sdx2.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, non-zero flags, invalid channel counts or sample rates, odd-sized stereo packets, truncated packets, or trailing bytes raise `Sdx2Error`.

## Layout

- `sdx2kit/sdx2.py` — SDX2 container parser and decoder
- `sdx2info.py` — CLI entry point printing JSON
- `examples/` — sample `.sdx2` audio streams
- `tests/` — unit tests

## Running

```
python3 sdx2info.py examples/sdx2_mono.sdx2 examples/sdx2_stereo.sdx2
python3 -m unittest discover -s tests
```
