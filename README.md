# yadpcmkit

Yamaha ADPCM (`ADPCM_YAMAHA`) and Sega Dreamcast AICA (`ADPCM_AICA`) 4-bit ADPCM audio decoder.

## Container Framing (`.yadp`)

12-byte little-endian header: `b"YADP"` (4B), `mode` (u8: `0=yamaha`, `1=aica`), `channels` (u8), `reset_per_packet` (u8: `0/1`), `reserved` (u8: `0`), `sample_rate` (u16), `num_packets` (u16). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len`.

## Output

`yadpcmkit.yadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `mode` | `"yamaha"` or `"aica"` |
| `channels` | Channel count (`1..2` for Yamaha, `1..4` for AICA) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets decoded |
| `samples` | Total decoded PCM frames (samples per channel) |
| `duration` | Duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute 16-bit signed PCM value |
| `crc32` | Hex CRC-32 of interleaved little-endian signed 16-bit PCM |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM sample values |

Invalid headers, bad flags, empty/truncated/trailing payloads, or unaligned AICA packets raise `YadpcmError`.

## Packet semantics

- **Yamaha** (`ADPCM_YAMAHA`): bytes are consumed low nibble first. Mono uses both nibbles for the single channel; stereo maps the low nibble to channel 0 and the high nibble to channel 1. The predictor uses C-style truncating division by 8 and is clamped to the signed 16-bit range; the step is clamped to `127..24567` and a zero step re-primes to `127`.
- **AICA** (`ADPCM_AICA`): each packet payload is split into `channels` equal planar blocks. Every block is decoded low nibble first using the standard IMA step/index tables (step index clamped to `0..88`).
- Decoder state (predictor + step/index) carries across packets unless `reset_per_packet` is `1`, in which case every packet after the first restarts from the initial state.

## Layout

- `yadpcmkit/yadpcm.py` — decoder implementation
- `yadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.yadp` streams
- `tests/` — unit tests

## Running

```
python3 yadpcminfo.py examples/yamaha_stereo.yadp examples/aica_planar.yadp
python3 -m unittest discover -s tests
```
