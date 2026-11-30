# maxiskit

Electronic Arts Maxis XA (`ADPCM_EA_MAXIS_XA`) audio decoder conforming to FFmpeg's `AV_CODEC_ID_ADPCM_EA_MAXIS_XA` and `libavformat/xa.c`.

## Container Framing (`.mxa`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"MAXISXA0"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `data_size` (payload byte length; must equal `file_size - 16`) |

The payload is segmented sequentially into standard Maxis XA blocks (`15 * channels` bytes per full block) per FFmpeg `libavformat/xa.c` and decoded continuously across blocks per `AV_CODEC_ID_ADPCM_EA_MAXIS_XA` while preserving per-channel filter history. A final partial block shorter than `15 * channels` bytes is decoded up to the complete per-channel data byte pairs available in that block (ignoring any trailing incomplete pair or header-only tail); payloads yielding zero decoded samples are rejected.

## Output

`maxiskit.maxis.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `blocks` | Number of blocks that produced decoded samples |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel counts, non-zero flags, mismatched or truncated `data_size`, trailing bytes beyond `16 + data_size`, or payloads producing zero decoded samples raise `MaxisError`.

## Layout

- `maxiskit/maxis.py` — `MAXISXA0` container parser and `ADPCM_EA_MAXIS_XA` decoder
- `maxisinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.mxa` audio streams
- `tests/` — unit tests

## Running

```
python3 maxisinfo.py examples/maxis_mono.mxa examples/maxis_stereo.mxa
python3 -m unittest discover -s tests
```
