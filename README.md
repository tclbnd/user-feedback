# ircamkit

Berkeley/IRCAM/CARL SoundFile (`.sf`) container demuxer and audio decoder.

## Output

`ircamkit.ircam.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `endian` | `"le"` or `"be"` determined from the 4-byte IRCAM magic |
| `sample_rate` | Rounded integer sample rate from IEEE-754 float32 header field |
| `channels` | Channel count |
| `codec` | Codec name (`pcm_s8`, `pcm_s16le/be`, `pcm_s24le/be`, `pcm_s32le/be`, `pcm_f32le/be`, `pcm_f64le/be`, `pcm_alaw`, `pcm_mulaw`) |
| `block_align` | Bytes per multi-channel sample frame |
| `comment` | Decoded `SF_COMMENT` string from 1024-byte header tags (`""` if absent) |
| `max_pos` | Per-channel peak sample positions from `SF_MAXAMP` tag (`[]` if absent) |
| `frames` | Number of multi-channel sample frames |
| `duration` | Duration in seconds rounded to 6 decimals |
| `peak` | Max absolute amplitude after decoding to signed 16-bit PCM |
| `streams` | Single-element list `{kind, codec, sample_rate, channels, frames, bytes, raw_crc32, pcm16_crc32}` |

PCM16 normalization maps 8/24/32-bit integers by bit-shift, float/double by `round(x * 32767)` clamped to `[-32768, 32767]`, and A-law/u-law via ITU-T G.711 decoding. Invalid headers, tags, or unaligned payloads raise `IrcamError`.

## Layout

- `ircamkit/ircam.py` — parser & decoder
- `ircaminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.sf` files
- `tests/` — unit tests

## Running

```
python3 ircaminfo.py examples/vax_s16le.sf examples/sun_be_alaw.sf
python3 -m unittest discover -s tests
```
