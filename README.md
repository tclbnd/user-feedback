# astkit

Nintendo GameCube/Wii `AST` (`.ast` `STRM`/`BLCK`) audio container demuxer and decoder conforming to the Nintendo AST specification and FFmpeg `libavformat/astdec.c` + `AV_CODEC_ID_ADPCM_AFC` / `AV_CODEC_ID_PCM_S16BE_PLANAR`.

## Container Overview

Native big-endian `.ast` stream:

- 64-byte `STRM` header carrying body size, codec (`0 = adpcm_afc`, `1 = pcm_s16be_planar`), bit depth (`16`), channel count (`1..6`), loop flag, sample rate, total samples per channel, loop start/end sample positions, and first block size per channel.
- Sequential `BLCK` chunks, each prefixed with a 32-byte header (`BLCK` magic, per-channel byte size, and padding) followed by planar per-channel audio payloads.

## Output

`astkit.ast.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `codec` | `"adpcm_afc"` or `"pcm_s16be_planar"` |
| `channels` | Channel count (`1..6`) |
| `sample_rate` | Sample rate in Hz |
| `looped` | Boolean indicating whether the stream loops |
| `loop_start` | Loop start position in samples |
| `loop_end` | Loop end position in samples |
| `first_block_size` | First block per-channel byte size from the `STRM` header |
| `frames` | Number of `BLCK` chunks demuxed |
| `samples` | Output decoded PCM samples per channel (trimmed to header `total_samples`) |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[ch0[0], ch1[0], ...]`) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |
| `streams` | Single-element list `[{kind, codec, sample_rate, channels, samples, blocks, crc32}]` |

Invalid headers, mismatched body sizes, unsupported codecs or bit depths, invalid loop bounds, unknown chunks, unaligned block sizes, or truncated payloads raise `AstError`.

## Layout

- `astkit/ast.py` — AST demuxer and PCM16BE/AFC decoder
- `astinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.ast` files
- `tests/` — unit tests

## Running

```
python3 astinfo.py examples/mono_pcm.ast examples/stereo_afc.ast
python3 -m unittest discover -s tests
```
