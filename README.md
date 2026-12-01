# dat4kit

Eurocom `ADPCM_IMA_DAT4` audio decoder conforming to FFmpeg `AV_CODEC_ID_ADPCM_IMA_DAT4` (`libavcodec/adpcm.c` and `libavformat/musx.c`).

## Container Framing (`.dat4`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"DAT4AUD0"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1..6`) |
| 11 | 1 | `u8` | `reserved` (must be `0`) |
| 12 | 4 | `u32` | `block_count` (number of multi-channel `ADPCM_IMA_DAT4` block groups) |

Immediately following the header are `block_count` consecutive block groups with no trailing bytes. Each block group has size `32 * channels` bytes (`0x20 * channels`, matching `libavformat/musx.c`) and decodes 56 signed 16-bit PCM samples per channel per FFmpeg `AV_CODEC_ID_ADPCM_IMA_DAT4`, interleaved frame-by-frame in the output stream.

## Output

`dat4kit.dat4.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1..6`) |
| `sample_rate` | Sample rate in Hz |
| `blocks` | Number of multi-channel block groups decoded |
| `samples` | Total decoded PCM samples per channel (`blocks * 56`) |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero reserved bytes, truncated block data, or trailing bytes raise `Dat4Error`.

## Layout

- `dat4kit/dat4.py` — `DAT4AUD0` container parser and `ADPCM_IMA_DAT4` decoder
- `dat4info.py` — CLI entry point printing JSON
- `examples/` — sample `.dat4` files
- `tests/` — unit tests

## Running

```
python3 dat4info.py examples/dat4_mono.dat4 examples/dat4_stereo.dat4
python3 -m unittest discover -s tests
```
