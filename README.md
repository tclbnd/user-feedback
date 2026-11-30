# vqfkit

NTT TwinVQ (`.vqf`) bit-framed audio container demuxer.

## Output

`vqfkit.vqf.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `version` | 8-char TwinVQ version string (`"97012000"` or `"00052200"`) |
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `bit_rate` | Stream bit rate in bits per second |
| `samples_per_frame` | Decoded PCM samples represented by each TwinVQ frame (`512`, `1024`, or `2048`) |
| `frame_bit_len` | Bit length of each packed TwinVQ frame |
| `dsiz` | Value from `DSIZ` chunk (`0` if absent) |
| `metadata` | Dict of parsed text metadata tags (normalized keys: `NAME`→`title`, `AUTH`→`author`, `COMT`→`comment`, `(c) `→`copyright`, `ALBM`→`album`, `TRCK`→`track`) |
| `extradata_hex` | Lowercase hex of the 12-byte `COMM` extradata |
| `frames` | Number of complete demuxed TwinVQ frame packets |
| `duration` | Total duration in samples per channel (`frames * samples_per_frame`) |
| `packet_skip_bits` | List of leading skip-bit counts (`pkt[0]`) for each demuxed frame packet |
| `packet_sizes` | List of byte lengths for each demuxed frame packet (including the 2-byte alignment prefix) |
| `packets_crc32` | Hex CRC-32 of all demuxed TwinVQ frame packets concatenated |

Invalid magics, malformed headers, missing `COMM`/`DATA`, unsupported rate/bitrate modes, or invalid channel counts raise `VqfError`.

## Layout

- `vqfkit/vqf.py` — demuxer implementation
- `vqfinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.vqf` files
- `tests/` — unit tests

## Running

```
python3 vqfinfo.py examples/stereo_44k.vqf examples/mono_22k.vqf
python3 -m unittest discover -s tests
```
