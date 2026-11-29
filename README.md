# kvagkit

Simon & Schuster Interactive KVAG (`.kvag`) container and `ADPCM_IMA_SSI` audio decoder.

## Output

`kvagkit.kvag.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` for mono, `2` for stereo) |
| `sample_rate` | Sample rate in Hz |
| `data_size` | Declared ADPCM payload byte length |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, non-positive sample rates, or payloads shorter than `data_size` raise `KvagError`.

## Layout

- `kvagkit/kvag.py` — parser and decoder implementation
- `kvaginfo.py` — CLI entry point printing JSON
- `examples/` — sample `.kvag` files
- `tests/` — unit tests

## Running

```
python3 kvaginfo.py examples/ssi_stereo.kvag examples/ssi_mono.kvag
python3 -m unittest discover -s tests
```
