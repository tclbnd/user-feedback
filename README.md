# smjpegkit

Loki SDL Motion JPEG (`.mjpg` / SMJPEG) multimedia container demuxer and `APCM` IMA-ADPCM decoder.

## Output

`smjpegkit.smjpeg.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `version` | Container version integer |
| `duration` | Declared container duration in seconds (`duration_ms / 1000`, rounded to 6 decimals) |
| `comment` | Decoded `_TXT` comment string (`""` if absent) |
| `frames` | Total number of demuxed `vidD` and `sndD` packets |
| `streams` | List of stream dicts in header declaration order (`video`: `{kind, codec, width, height, declared_frames, packets, bytes, crc32}`; `audio`: `{kind, codec, sample_rate, channels, packets, bytes, crc32, pcm16_crc32}`) |
| `packets` | List of `{stream, pts_ms, size, crc32}` for each demuxed packet |

Audio `codec` is `"adpcm_ima_smjpeg"` (`APCM`) or `"pcm_s16le"` (`NONE`); video `codec` is `"mjpeg"` (`JFIF`). Invalid headers, missing `HEND`, orphan data packets, invalid `step_index`, or truncated chunks raise `SmjpegError`.

## Layout

- `smjpegkit/smjpeg.py` — demuxer & APCM decoder
- `smjpeginfo.py` — CLI entry point printing JSON
- `examples/` — sample `.mjpg` files
- `tests/` — unit tests

## Running

```
python3 smjpeginfo.py examples/av_apcm.mjpg examples/audio_pcm.mjpg
python3 -m unittest discover -s tests
```
