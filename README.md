# s302mkit

SMPTE 302M AES3 broadcast PCM audio unpacker and inspector.

## Container Framing (`.s302`)

8-byte little-endian header: `b"S302"` (4B), `non_pcm_mode` (u8: `0=copy`, `1=drop`, `2=decode_copy`, `3=decode_drop`), `reserved` (u8: `0`), `num_packets` (u16). Followed by `num_packets` packets each prefixed with LE u32 `pkt_len` containing a raw SMPTE 302M packet (4-byte AES3 header + payload).

## Output

`s302mkit.s302m.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `sample_rate` | Always `48000` |
| `channels` | Channel count from first PCM packet (`2`, `4`, `6`, `8`; `0` if none decoded) |
| `layout` | `"stereo"` (2), `"quad"` (4), `"5.1"` (6), `"5.1+downmix"` (8), or `""` |
| `bits` | Raw sample bit depth (`16`, `20`, or `24`; `0` if none decoded) |
| `sample_fmt` | `"s16le"` for 16-bit, `"s32le"` (MSB-aligned) for 20/24-bit, or `""` |
| `packets` | Number of packets contributing to the output byte stream |
| `samples` | Total decoded PCM frames (samples per channel) |
| `non_pcm_types` | SMPTE 337M data types detected across packets (5-bit values) |
| `peak` | Maximum absolute signed output sample value (`int16` for 16-bit, `int32` for 20/24-bit) |
| `crc32` | Hex CRC-32 of concatenated little-endian output PCM bytes |

Invalid headers, mismatched frame sizes, unsupported bit depths, trailing bytes, or rejected non-PCM streams raise `S302mError`.

### Sample decoding

SMPTE 302M carries AES3 subframes. Each subframe holds `bits` audio bits,
transmitted **LSB first**, followed by the four V/U/C/P status bits (discarded).
The payload bit stream itself is MSB first (bit 7 of each byte first), so the
extracted sample word must be bit-reversed before sign extension - this is the
step that a naive "grab two bytes" reader gets wrong, producing white noise.

20-bit and 24-bit samples are left-shifted by `32 - bits` so that they occupy
the most significant bits of a signed 32-bit word (`s32le`); 16-bit samples are
emitted natively as `s16le`.

### `non_pcm_mode`

The container's `non_pcm_mode` byte controls SMPTE 337M non-PCM bursts
(`Pa = 0xF872`, `Pb = 0x4E1F`). It is interpreted as two independent bits:

| Mode | Name | Decode burst header | Output |
|---|---|---|---|
| `0` | copy | no | raw AES3 payload copied |
| `1` | drop | no | discarded |
| `2` | decode_copy | yes | burst payload only (header stripped) |
| `3` | decode_drop | yes | discarded |

Detected non-PCM payloads are never decoded as PCM and never contribute to
`channels`, `bits`, `samples`, or `peak`; only their data type is recorded in
`non_pcm_types`. Burst preambles are recognised in both word byte orders and in
bit-reversed AES3 spelling.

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
