# derfkit

Xilam `DERF` (`.adp`) audio container parser and `DERF_DPCM` decoder conforming to FFmpeg `libavformat/derf.c` and `libavcodec/dpcm.c` (`AV_CODEC_ID_DERF_DPCM`).

## Container Overview (`.adp`)

Native 12-byte little-endian `DERF` header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 4 | bytes | Magic `b"DERF"` |
| 4 | 4 | `u32` | `channels` (`1` mono or `2` stereo) |
| 8 | 4 | `u32` | `data_size` (payload byte count following the header) |

The native sample rate is fixed at `22050` Hz per FFmpeg `libavformat/derf.c`. Raw `DERF_DPCM` bytes begin at offset 12 with exact length `data_size` and no trailing bytes. For stereo streams, `data_size` must be even so both channels have equal sample counts. Decoding produces signed 16-bit interleaved PCM per FFmpeg `AV_CODEC_ID_DERF_DPCM`.

## Output

`derfkit.derf.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Fixed sample rate (`22050`) |
| `data_size` | Declared payload size in bytes |
| `samples` | Total decoded PCM samples per channel (`data_size // channels`) |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded signed 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, unsupported channel counts, odd stereo `data_size`, truncated payloads, or trailing bytes raise `DerfError`.

## Layout

- `derfkit/derf.py` — `DERF` container parser and `DERF_DPCM` decoder
- `derfinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.adp` audio files
- `tests/` — unit tests

## Running

```
python3 derfinfo.py examples/derf_mono.adp examples/derf_stereo.adp
python3 -m unittest discover -s tests
```
