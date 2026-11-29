# apmkit

Ubisoft Rayman 2 (`.apm`) container and `ADPCM_IMA_APM` audio decoder.

## Output

`apmkit.apm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `block_align` | Block alignment field from header |
| `data_size` | Declared ADPCM payload byte length |
| `samples` | Total decoded PCM samples per channel |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, missing `vs12`/`DATA` markers, unsupported saved-sample streams, truncated payloads, or misaligned stereo byte counts raise `ApmError`.

## Layout

- `apmkit/apm.py` — container parser and ADPCM decoder
- `apminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.apm` files
- `tests/` — unit tests

## Running

```
python3 apminfo.py examples/stereo_asymmetric.apm examples/mono_seeded.apm
python3 -m unittest discover -s tests
```
