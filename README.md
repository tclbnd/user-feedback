# eaadpcmkit

Electronic Arts 2nd-order predictive ADPCM (`ADPCM_EA`) audio decoder.

## Container Framing (`.eadp`)

12-byte little-endian header: `b"EADP"` (4B), `channels` (u8: `1` or `2`), `reserved` (u8: `0`), `sample_rate` (u16), `num_packets` (u32). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len`, where each packet carries a raw FFmpeg `ADPCM_EA` packet (12-byte header + 30-byte stereo or 15-byte mono 28-sample pieces).

## Output

`eaadpcmkit.eaadpcm.parse(data: bytes) -> dict` returns:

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

Invalid headers, out-of-range sample counts or filter/shift indices, truncated payloads, or trailing bytes raise `EaAdpcmError`.

## Layout

- `eaadpcmkit/eaadpcm.py` — decoder implementation
- `eaadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.eadp` streams
- `tests/` — unit tests

## Running

```
python3 eaadpcminfo.py examples/stereo_ea.eadp examples/mono_ea.eadp
python3 -m unittest discover -s tests
```
