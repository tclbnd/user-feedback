# amvadpcmkit

AMV portable player mono IMA ADPCM (`ADPCM_IMA_AMV`) audio decoder.

## Container Framing (`.amva`)

12-byte little-endian header: `b"AMVA"` (4B), `sample_rate` (u32), `num_packets` (u32). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len` carrying a raw `ADPCM_IMA_AMV` packet.

## Output

`amvadpcmkit.amvadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Always `1` (mono) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets parsed |
| `samples` | Total decoded PCM samples |
| `packet_samples` | List of decoded sample counts per packet |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 signed 16-bit PCM samples |
| `crc32` | Hex CRC-32 of little-endian `int16` PCM output |

Invalid headers, out-of-range `step_index`, invalid `coded_samples`, truncated packets, or trailing bytes raise `AmvAdpcmError`.

## Layout

- `amvadpcmkit/amvadpcm.py` — decoder implementation
- `amvadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.amva` streams
- `tests/` — unit tests

## Running

```
python3 amvadpcminfo.py examples/amv_dual.amva examples/amv_odd.amva
python3 -m unittest discover -s tests
```
