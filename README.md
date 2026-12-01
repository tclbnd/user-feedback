# dvaudiokit

IEC 61834 `DV Audio` (`DVAUDIO`) compact audio block decoder conforming to FFmpeg `libavcodec/dvaudiodec.c`, `libavcodec/dvaudio.h`, and `libavformat/dv.c`.

## Container Framing (`.dva`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"DVAUDPK0"` |
| 8 | 2 | `u16` | `block_size` (`7200` for 525/60 NTSC or `8640` for 625/50 PAL) |
| 10 | 1 | `u8` | `bits_per_sample` (`16` linear big-endian or `12` nonlinear companded) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `frame_count` (number of DV audio frames following the header) |

Following the header are `frame_count` frames, each prefixed with a little-endian `u32` byte length `pkt_size` (must equal `block_size`) and `pkt_size` raw DV audio DIF block bytes, with no trailing bytes after the last frame.

For each frame:

- The AAUX source pack payload starts at byte offset `244` inside the frame: `af_size = src[244] & 0x3F`, `freq_code = (src[247] >> 3) & 0x07` (`0` = 48000 Hz, `1` = 44100 Hz, `2` = 32000 Hz), and `quant_code = src[247] & 0x07` (`0` = 16-bit, `1` = 12-bit; must match `bits_per_sample`). All frames in a stream must share the same sample rate.
- Per-frame sample count follows `dv_get_audio_sample_count`: `af_size + min_samples`, where `min_samples` is `(1896, 1742, 1264)` for PAL (`8640`) and `(1580, 1452, 1053)` for NTSC (`7200`) for `(48000, 44100, 32000)` Hz respectively. Sample count must not exceed DIF payload capacity (`(24 if 12-bit else 36) * b`, where `a = 18` PAL / `15` NTSC and `b = 3 * a`).
- Sample pair `i` is unshuffled from byte offset `80 * ((21 * (i % 3) + 9 * (i // 3) + ((i // a) % 3)) % b) + (2 + is_12bit) * (i // b) + 8`.
  - 16-bit linear: left channel big-endian `int16` at `v[0..1]`, right channel big-endian `int16` at `v[4320..4321]` (PAL) or `v[3600..3601]` (NTSC); audio error code `0x8000` is silenced to `0`.
  - 12-bit nonlinear: `lc = (v[0] << 4) | ((v[2] >> 4) & 0x0F)`, `rc = (v[1] << 4) | (v[2] & 0x0F)`; audio error code `0x800` is silenced to `0`, and all other codes expand to signed 16-bit PCM via `dv_audio_12to16`.

## Output

`dvaudiokit.dvaudio.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `system` | `"PAL"` (`8640`) or `"NTSC"` (`7200`) |
| `bits_per_sample` | `12` or `16` |
| `channels` | Always `2` (stereo interleaved `[L0, R0, ...]`) |
| `sample_rate` | Sample rate in Hz (`48000`, `44100`, `32000`, or `0` if `frames == 0`) |
| `frames` | Number of frames declared in the container |
| `frame_samples` | List of decoded per-channel sample counts for each frame |
| `samples` | Total decoded PCM samples per channel across all frames |
| `duration` | Audio duration in seconds rounded to 6 decimals (`0.0` if empty) |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]`) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, unsupported `block_size` or `bits_per_sample`, non-zero `flags`, wrong frame lengths, invalid AAUX sample-rate or quantization codes, cross-frame sample-rate changes, sample counts exceeding DIF block capacity, truncated data, or trailing bytes raise `DvAudioError`.

## Layout

- `dvaudiokit/dvaudio.py` — `DVAUDPK0` container parser and IEC 61834 `DVAUDIO` decoder
- `dvaudioinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.dva` audio streams
- `tests/` — unit tests

## Running

```
python3 dvaudioinfo.py examples/ntsc_16bit.dva examples/pal_12bit.dva
python3 -m unittest discover -s tests
```
