# zorkkit

Activision Zork 8-bit ADPCM (`ADPCM_ZORK`) audio decoder.

## Container Framing (`.zork`)

16-byte little-endian header: `b"ZORK"` (4B), `channels` (u16: `1` or `2`), `reset_per_packet` (u16: `0` or `1`), `sample_rate` (u32), `num_packets` (u32). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len` containing raw `ADPCM_ZORK` bytes.

## Output

`zorkkit.zork.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` / `sample_rate` | Audio stream parameters |
| `packets` | Number of packets parsed |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, empty or misaligned packets, truncated streams, or trailing bytes raise `ZorkError`.

## Layout

- `zorkkit/zork.py` — decoder implementation
- `zorkinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.zork` streams
- `tests/` — unit tests

## Running

```
python3 zorkinfo.py examples/zork_mono.zork examples/zork_stereo.zork
python3 -m unittest discover -s tests
```
