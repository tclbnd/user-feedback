# alpkit

High Voltage Software ALP (`.tun` / `.pcm`) container and `ADPCM_IMA_ALP` audio decoder.

## Output

`alpkit.alp.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `variant` | `"tun"` (`header_size == 8`) or `"pcm"` (`header_size == 12`) |
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz (`22050` for `"tun"`, header u32 for `"pcm"`) |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, missing `ADPCM` marker, unsupported `header_size` or sample rates (`> 44100` or `0`), or misaligned stereo payloads raise `AlpError`.

## Layout

- `alpkit/alp.py` — parser and decoder implementation
- `alpinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.alp` files
- `tests/` — unit tests

## Running

```
python3 alpinfo.py examples/tun_stereo.alp examples/pcm_mono.alp
python3 -m unittest discover -s tests
```
