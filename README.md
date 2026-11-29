# eaadpcmkit

Electronic Arts 2nd-order predictive ADPCM (`ADPCM_EA`) audio decoder.

## Container Framing (`.eadp`)

12-byte little-endian header: `b"EADP"` (4B), `channels` (u8: `1` or `2`), `reserved` (u8: `0`), `sample_rate` (u16), `num_packets` (u32). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len`, where each packet carries a raw FFmpeg `ADPCM_EA` packet (12-byte header + 30-byte stereo or 15-byte mono 28-sample pieces).

## ADPCM_EA bitstream

Each raw packet starts with a 12-byte header: a LE u32 sample count (always a positive multiple of 28), then the second-order predictor history as signed 16-bit words — `s1, s2` plus 4 padding bytes for mono, or `left1, left2, right1, right2` for stereo.

Pieces reconstruct 28 samples per channel:

- **Mono 15-byte piece:** one factor byte + 14 nibble bytes (28 high-then-low 4-bit residuals). The factor byte packs the **shift index in its high nibble** and the coefficient-table index in its low nibble.
- **Stereo 30-byte piece:** two factor bytes (left, right) + 28 nibble bytes whose even/odd nibbles carry the left/right residuals respectively. Each factor byte uses the conventional layout: coefficient index in the high nibble, shift index in the low nibble.

Every residual is sign-extended from 4 bits and combined with the Q8 fixed-point second-order predictor

```
predictor = ((prev1 * coeff1) + (prev2 * coeff2) + 0x80) >> 8   # rounded shift
sample    = clamp_s16(predictor + (residual << shift))
```

using the 15-entry FFmpeg `adpcm_ea_coef` table. Predictor state carries across pieces within a packet and is re-initialised from each packet's header words.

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
