# afckit

Nintendo GameCube AFC (`.afc`) ADPCM audio decoder.

## Header Layout (32-byte big-endian)

- `0..4`: `data_size` (BE u32)
- `4..8`: `total_samples` (BE u32, per channel)
- `8..10`: `sample_rate` (BE u16)
- `10..12`: `channels` (BE u16; `0` means default stereo `2`, otherwise `1..4`)
- `12..16`: `loop_flag` (BE u32: `0` or `1`)
- `16..20`: `loop_start` (BE u32)
- `20..24`: `loop_end` (BE u32)
- `24`: `block_samples` (u8; `0` means 16 samples/block per channel, otherwise multiple of 16)
- `25..32`: reserved padding

Static filter coefficients are provided in `afckit/tables.py`.

## Output

`afckit.afc.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `sample_rate` | Sample rate in Hz |
| `channels` | Effective channel count (`1..4`) |
| `samples` | Decoded PCM frames (per channel, truncated to `total_samples`) |
| `loop` | Boolean loop flag |
| `loop_start` | Loop start sample index (`0` when `loop` is `False`) |
| `duration` | Duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute signed 16-bit PCM sample value |
| `crc32` | Hex CRC-32 of interleaved little-endian signed 16-bit PCM |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM sample values |

Invalid headers, unaligned data sizes, out-of-range sample counts or loop bounds raise `AfcError`.

## Layout

- `afckit/afc.py` — decoder implementation
- `afckit/tables.py` — static filter coefficient table
- `afcinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.afc` files
- `tests/` — unit tests

## Running

```
python3 afcinfo.py examples/stereo_std.afc examples/multi_block.afc
python3 -m unittest discover -s tests
```
