# xwmakit

Microsoft XAudio 2 xWMA (`.xwm`) RIFF audio container demuxer.

## Output

`xwmakit.xwma.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `codec` | `"wmav2"` (`0x0161`) or `"wmapro"` (`0x0162`) |
| `channels` / `sample_rate` / `bits_per_sample` | Audio stream parameters from `fmt ` |
| `bit_rate` | Effective stream bitrate in bits per second |
| `block_align` | Block alignment field from `fmt ` |
| `extradata_hex` | Lowercase hex of codec extradata (explicit or synthesized) |
| `duration` | Total stream duration in samples per channel |
| `frames` | Number of demuxed audio packets |
| `packet_sizes` | List of byte sizes for each demuxed audio packet |
| `seek_index` | List of `[byte_offset, sample_timestamp]` entries built from `dpds` (`[]` if no `dpds`) |
| `data_crc32` | Hex CRC-32 of the raw `data` chunk payload |

Malformed RIFF/XWMA headers, unsupported codec tags, duplicate or empty `dpds` chunks, missing `data`, or truncated payloads raise `XwmaError`.

## Layout

- `xwmakit/xwma.py` — demuxer implementation
- `xwmainfo.py` — CLI entry point printing JSON
- `examples/` — sample `.xwm` files
- `tests/` — unit tests

## Running

```
python3 xwmainfo.py examples/wmav2_dpds.xwm examples/wmapro_6ch.xwm
python3 -m unittest discover -s tests
```
