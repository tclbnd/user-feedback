# psxadpcmkit

Sony PlayStation SPU ADPCM (`ADPCM_PSX`) 16-byte block audio decoder conforming to the PlayStation SPU ADPCM hardware specification (PSX-SPX).

## Container Format (`PSXADPCM`)

24-byte little-endian header followed by `data_size` bytes of 16-byte SPU ADPCM blocks:

| Offset | Type | Field | Notes |
|---|---|---|---|
| `0..8` | `8B` | magic | Must be `b"PSXADPCM"` |
| `8..12` | `u32` | `sample_rate` | Positive sample rate in Hz |
| `12..14` | `u16` | `channels` | Channel count (`1..8`) |
| `14..16` | `u16` | `reserved` | Must be `0` |
| `16..20` | `u32` | `interleave` | Mono: `0` or positive multiple of `16`; multi-channel (`>= 2`): positive multiple of `16` |
| `20..24` | `u32` | `data_size` | Declared ADPCM byte length (`24 + data_size <= len(data)`); mono multiple of `16`, multi-channel multiple of `channels * interleave` (`0` allowed) |

For multi-channel streams, payload alternates chunks of `interleave` bytes for each channel in order (`ch0`, `ch1`, ..., `ch(N-1)`), repeating until `data_size`. Each channel maintains independent decoder history. If channels terminate at different block counts via SPU end flags, shorter channels are zero-padded to the longest decoded channel length, and samples are interleaved frame-by-frame `[ch0[0], ch1[0], ..., ch(N-1)[0], ...]`. Trailing bytes beyond `24 + data_size` are ignored.

## Output

`psxadpcmkit.psxadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1..8`) |
| `sample_rate` | Sample rate in Hz |
| `interleave` | Interleave stride in bytes from header |
| `blocks_per_channel` | Decoded 16-byte blocks per channel (max across channels) |
| `samples` | Decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | 8-char lowercase hex CRC-32 of interleaved little-endian `int16` PCM bytes |

Invalid headers, bad channel/interleave alignment, out-of-range filter indices, or truncated payloads raise `PsxAdpcmError`.

## Layout

- `psxadpcmkit/psxadpcm.py` — PSX SPU ADPCM decoder
- `psxadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.psxa` files
- `tests/` — unit tests

## Running

```
python3 psxadpcminfo.py examples/spu_mono.psxa examples/spu_stereo.psxa
python3 -m unittest discover -s tests
```
