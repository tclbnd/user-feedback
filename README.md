# mdeckit

Sony PlayStation `MDEC` (Motion Decoder) 16-bit RLE intra macroblock video decoder conforming to the PSX-SPX MDEC hardware specification and FFmpeg `libavcodec/mdec.c`.

## Container Format (`.mdec`)

12-byte little-endian container header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"PSXMDEC0"` |
| 8 | 2 | `u16` | `flags` (reserved, must be `0`) |
| 10 | 2 | `u16` | `frame_count` (`> 0`) |

Following the header are `frame_count` frames, each prefixed by a little-endian `u32` byte length `pkt_size` and `pkt_size` raw MDEC frame bytes. No trailing bytes are allowed after the last frame.

### MDEC Frame Structure

Each frame starts with a 12-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 2 | `u16` | `width` (`> 0`, output cropped to exact width) |
| 2 | 2 | `u16` | `height` (`> 0`, output cropped to exact height) |
| 4 | 2 | `u16` | `magic` (must be `0x3800`) |
| 6 | 2 | `u16` | `qscale` (nominal frame quantizer in `1..63`) |
| 8 | 2 | `u16` | `version` (`2` = absolute 10-bit DC, `3` = per-frame differential DC) |
| 10 | 2 | `u16` | `reserved` (must be `0`) |

Immediately after the 12-byte frame header is an even-length (`>= 2` bytes) stream of 16-bit little-endian words (`bswap16` swapped to big-endian halfwords for MSB-first bit reading: bits `15..10` high, bits `9..0` low).

- **Macroblock & Block Order**: Grid size is `mb_w = (width + 15) // 16` by `mb_h = (height + 15) // 16`. Macroblocks are stored in **column-major top-to-bottom order** (`mx = 0..mb_w-1` outer, `my = 0..mb_h-1` inner). Each macroblock contains 6 8×8 blocks in strict MDEC order: `Cr`, `Cb`, `Y0` (top-left), `Y1` (top-right), `Y2` (bottom-left), `Y3` (bottom-right).
- **16-bit RLE Block Decoding**:
  - First 16-bit word of a block (must not be `0xFE00`): `blk_q = (hdr >> 10) & 0x3F`, `raw_dc = signed10(hdr & 0x3FF)` (`-512..511`). For `version == 2`, `dc = raw_dc`; for `version == 3`, per-frame `last_dc` (`[0, 0, 0]` for `Cr`, `Cb`, `Y`) accumulates `last_dc[comp] += raw_dc` and `dc = last_dc[comp]`. `block[0] = clip(dc * MDEC_QUANT[0], -1024, 1023)` where the standard PSX MDEC 8×8 quantization matrix begins with `2, 16, 19, 22, 26, 27, 29, 34, ...` (`MDEC_QUANT[0] = 2`).
  - Subsequent 16-bit words decode AC coefficients until `0xFE00` (End-of-Block): `run = (w >> 10) & 0x3F`, `level = signed10(w & 0x3FF)`, `k += run + 1` (`k >= 64` raises `MdecError`).
  - When `blk_q == 0` (hardware unquantized mode), AC coefficients bypass Zigzag scan and quantization: `block[k] = clip(level * 2, -1024, 1023)`.
  - When `blk_q > 0`, `pos = ZIGZAG[k]` and `block[pos] = clip(trunc(level * MDEC_QUANT[pos] * blk_q / 8), -1024, 1023)` (truncation toward zero).
  - After all macroblocks of a frame are decoded, any remaining 16-bit words in the frame payload must be `0xFE00` DMA padding words.
- **8×8 IDCT & Color Conversion**:
  - Each 8×8 block undergoes standard orthonormal 2D Type-II IDCT, rounded with `floor(v + 0.5)` and clamped to `[-128, 127]`.
  - Pixels are cropped to `width × height` (4:2:0 chroma `Cb[y >> 1][x >> 1]`, `Cr[y >> 1][x >> 1]`) and converted to `RGB24` using the PSX MDEC color matrix (`yv = Y + 128`):
    - `R = clip_u8(floor(yv + 1.402 * Cr + 0.5))`
    - `G = clip_u8(floor(yv - 0.3437 * Cb - 0.7143 * Cr + 0.5))`
    - `B = clip_u8(floor(yv + 1.772 * Cb + 0.5))`

## Output

`mdeckit.mdec.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `frame_count` | Number of decoded frames |
| `frames` | List of `{index, width, height, qscale, version, macroblocks, crc32}` where `crc32` is the 8-char lowercase hex CRC-32 of that frame's cropped `RGB24` bytes |
| `crc32` | 8-char lowercase hex CRC-32 over the concatenation of all frames' cropped `RGB24` bytes |

Invalid container headers, non-zero flags or reserved fields, zero frame count or dimensions, invalid frame magic (`!= 0x3800`), out-of-range `qscale`, unsupported `version`, odd-length or truncated bitstreams, AC index overflow, non-`0xFE00` trailing words, or trailing bytes after frames raise `MdecError`.

## Layout

- `mdeckit/mdec.py` — `PSXMDEC0` container parser and PlayStation MDEC intra video decoder
- `mdecinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.mdec` clips
- `tests/` — unit tests

## Running

```
python3 mdecinfo.py examples/logo_16x16.mdec examples/column_32x32.mdec
python3 -m unittest discover -s tests
```
