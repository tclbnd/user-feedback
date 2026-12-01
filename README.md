# cvsdkit

Bluetooth SCO Continuously Variable Slope Delta (`CVSD`) audio decoder conforming to Bluetooth Core Specification Vol 2, Part B, Section 9.2.

## Container Framing (`.cvsd`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"CVSD0000"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `flags` (bit 0: `bit_order`, `0` = LSB-first per byte, `1` = MSB-first per byte; upper 7 bits reserved and must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Each packet starts with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw CVSD bytes (no trailing bytes after the last packet). For stereo streams, packets must have an even byte length and alternate channel bytes (`ch0` byte then `ch1` byte), with each byte decoding 8 samples for its channel and emitted frame-interleaved (`[L0, R0, L1, R1, ...]`). Per-channel decoder state persists continuously across packets (including empty packets), using 10-bit fractional integer arithmetic (`Q10` arithmetic right shifts) per Bluetooth Core Specification Vol 2, Part B, Section 9.2 to produce signed 16-bit PCM samples.

## Output

`cvsdkit.cvsd.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `bit_order` | Bit extraction order string (`"lsb"` or `"msb"`) |
| `packets` | Number of packets declared in the container |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero reserved flags, odd-sized stereo packets, truncated packets, or trailing bytes raise `CvsdError`.

## Layout

- `cvsdkit/cvsd.py` — `CVSD0000` container parser and Bluetooth CVSD decoder
- `cvsdinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.cvsd` audio streams
- `tests/` — unit tests

## Running

```
python3 cvsdinfo.py examples/sco_mono_lsb.cvsd examples/sco_stereo_msb.cvsd
python3 -m unittest discover -s tests
```
