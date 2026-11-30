# qoakit

Quite OK Audio (`.qoa`) decoder implementing the QOA container and 4-tap LMS audio decoding specification.

## Container Format (`.qoa`)

All integer fields are big-endian:

- **File header (8 bytes)**: magic `b"qoaf"` (4B) + `total_samples` (`u32`, total samples per channel across all frames; must be positive).
- **Frames**: one or more consecutive QOA frames until end of file:
  - **Frame header (8 bytes)**: `channels` (`u8`, `1..8`), `sample_rate` (`u24`, positive Hz), `fsamples` (`u16`, samples per channel in this frame, `1..5120`), `fsize` (`u16`, total frame byte length).
  - **LMS state (`16 * channels` bytes)**: for each channel, 4 signed 16-bit `history` samples followed by 4 signed 16-bit `weights`.
  - **Slices (`ceil(fsamples / 20) * channels * 8` bytes)**: 64-bit slices interleaved by channel within each 20-sample slice group.

Channel count and sample rate must remain consistent across all frames, and the sum of per-channel frame samples must equal `total_samples` with no trailing data.

## Output

`qoakit.qoa.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1..8`) |
| `sample_rate` | Sample rate in Hz |
| `frames` | Number of QOA frames decoded |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, inconsistent stream parameters across frames, mismatched frame sizes or sample totals, truncated frames, or trailing bytes raise `QoaError`.

## Layout

- `qoakit/qoa.py` — QOA container parser and LMS audio decoder
- `qoainfo.py` — CLI entry point printing JSON
- `examples/` — sample `.qoa` streams
- `tests/` — unit tests

## Running

```
python3 qoainfo.py examples/qoa_mono.qoa examples/qoa_stereo.qoa
python3 -m unittest discover -s tests
```
