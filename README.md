# s302mkit

SMPTE 302M AES3 broadcast PCM audio unpacker and inspector.

## Container Framing (`.s302`)

8-byte little-endian header: `b"S302"` (4B), `non_pcm_mode` (u8: `0=copy`, `1=drop`, `2=decode_copy`, `3=decode_drop`), `reserved` (u8: `0`), `num_packets` (u16). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len` containing a raw SMPTE 302M packet (4-byte AES3 header + payload).

## Output

`s302mkit.s302m.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `sample_rate` | Always `48000` |
| `channels` | Channel count from first decoded packet (`2`, `4`, `6`, `8`; `0` if none decoded) |
| `layout` | `"stereo"` (2), `"quad"` (4), `"5.1"` (6), `"5.1+downmix"` (8), or `""` |
| `bits` | Raw sample bit depth (`16`, `20`, or `24`; `0` if none decoded) |
| `sample_fmt` | `"s16le"` for 16-bit, `"s32le"` (MSB-aligned) for 20/24-bit, or `""` |
| `packets` | Number of output packets emitted |
| `samples` | Total decoded PCM frames (samples per channel) |
| `non_pcm_types` | List of SMPTE 337M non-PCM data types detected across packets |
| `peak` | Maximum absolute signed output sample value (`int16` for 16-bit, `int32` for 20/24-bit) |
| `crc32` | Hex CRC-32 of concatenated little-endian output PCM bytes |

Invalid headers, mismatched frame sizes, unsupported bit depths, trailing bytes, or rejected non-PCM streams raise `S302mError`.

## Layout

- `s302mkit/s302m.py` — unpacker implementation
- `s302minfo.py` — CLI entry point printing JSON
- `examples/` — sample `.s302` streams
- `tests/` — unit tests

## Running

```
python3 s302minfo.py examples/stereo_16b.s302 examples/surround_24b.s302
python3 -m unittest discover -s tests
```
