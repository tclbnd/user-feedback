# ctadpcmkit

Creative Technology 4-bit ADPCM (`ADPCM_CT`) audio decoder.

## Container Framing (`.ctad`)

12-byte little-endian header: `b"CTAD"` (4B), `channels` (u8: `1` or `2`), `reset_per_packet` (u8: `0` or `1`), `reserved` (u16: `0`), `sample_rate` (u16), `num_packets` (u16). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len`.

## Output

`ctadpcmkit.ctadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of decoded packets |
| `samples` | Total decoded PCM frames (samples per channel) |
| `duration` | Duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute signed 16-bit PCM sample value |
| `crc32` | Hex CRC-32 of interleaved little-endian signed 16-bit PCM |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM sample values |

Invalid headers, non-zero reserved field, empty/truncated/trailing payloads raise `CtAdpcmError`.

## Layout

- `ctadpcmkit/ctadpcm.py` — decoder implementation
- `ctadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.ctad` streams
- `tests/` — unit tests

## Running

```
python3 ctadpcminfo.py examples/ct_mono.ctad examples/ct_stereo.ctad
python3 -m unittest discover -s tests
```
