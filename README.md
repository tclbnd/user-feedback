# bfwavkit

Nintendo Cafe/Wii U/Switch `BFWAV` (`FWAV`, `.bfwav`) binary wave container demuxer and `PCM8`/`PCM16` decoder conforming to the public NintendoWare `FWAV` specification.

## Container Overview

Native `.bfwav` binary container supporting both big-endian (`0xFEFF`, Wii U) and little-endian (`0xFFFE`, Switch) byte order marks:

- 64-byte `FWAV` header carrying magic, BOM, header size, format version, total file size, section count, and sized references to the `INFO` and `DATA` blocks.
- `INFO` block carrying sample encoding (`0 = pcm8`, `1 = pcm16`), loop flag, sample rate, loop start, total samples per channel, and channel table references pointing to per-channel data offsets within `DATA`.
- `DATA` block storing planar per-channel audio payloads decoded and interleaved frame-by-frame into signed 16-bit PCM.

## Output

`bfwavkit.bfwav.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `endian` | `"big"` or `"little"` detected from the header BOM |
| `version` | Format version integer (`u32`) from the `FWAV` header |
| `codec` | `"pcm8"` or `"pcm16"` |
| `channels` | Channel count (`1..6`) |
| `sample_rate` | Sample rate in Hz |
| `looped` | Boolean indicating whether the stream loops |
| `loop_start` | Loop start sample position |
| `loop_end` | Loop end sample position (`samples` when `looped` is `True`, otherwise `0`) |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty; `pcm8` signed 8-bit samples widened to int16 via `sample << 8`) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[ch0[0], ch1[0], ...]`) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |
| `streams` | Single-element list `[{kind, codec, sample_rate, channels, samples, crc32}]` |

Invalid headers, unrecognized BOM values, mismatched file or block sizes, missing `INFO`/`DATA` sections, unsupported encodings or channel counts, invalid loop flags or bounds, out-of-bounds channel references, or truncated channel data raise `BfwavError`.

## Layout

- `bfwavkit/bfwav.py` — `FWAV` demuxer and planar `PCM8`/`PCM16` decoder
- `bfwavinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.bfwav` files
- `tests/` — unit tests

## Running

```
python3 bfwavinfo.py examples/wiiu_mono_pcm16.bfwav examples/switch_stereo_pcm8.bfwav
python3 -m unittest discover -s tests
```
