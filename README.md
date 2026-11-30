# cineonkit

Kodak Cineon v4.5 (`.cin`) 10-bit motion-picture film scan decoder supporting big-endian and little-endian byte order, 32-bit left/right-justified RGB packing, linear RGB, and standard Kodak Cineon Log-to-Lin conversion.

## File Format (Kodak Cineon v4.5)

Minimum header length is `2048` bytes. All multi-byte header fields and 32-bit pixel words follow the endianness indicated by the file magic:

| Offset | Type | Field | Notes |
|---|---|---|---|
| `0..4` | `u32` | `magic` | `0x802A5FD7` (big-endian) or byte-swapped `0xD75F2A80` (little-endian) |
| `4..8` | `u32` | `image_offset` | Byte offset to pixel data (`>= 2048`, `<= len(data)`) |
| `20..24` | `u32` | `file_size` | Declared file size; if non-zero and `> len(data)`, raise `CineonError` |
| `192` | `u8` | `orientation` | Must be `0` (left-to-right, top-to-bottom) |
| `193` | `u8` | `channels` | Must be `3` (RGB) |
| `196 + 28*i` | `28B` | channel `i` (`0..2`) | `+0` `designator_0` (`0`=linear, `1`=Kodak printing density log; all 3 must match); `+1` `designator_1` (`1`=R, `2`=G, `3`=B); `+2` `bits_per_pixel` (`10`); `+4` `u32 width` (`> 0`, matching); `+8` `u32 height` (`> 0`, matching) |
| `680` | `u8` | `interleave` | Must be `0` (pixel-interleaved) |
| `681` | `u8` | `packing` | `5` (32-bit word, left-justified RGB) or `6` (32-bit word, right-justified RGB) |
| `682` | `u8` | `signed` | Must be `0` (unsigned) |
| `683` | `u8` | `sense` | Must be `0` (positive) |
| `684..688` | `u32` | `eol_padding` | End-of-line padding bytes appended after each scanline |

Trailing bytes after the declared scanline payload are ignored. Scanlines are
`width * 4 + eol_padding` bytes; the padding is skipped rather than decoded.
Packing `5` stores each 10-bit value in the top bits (`>> 22`, `>> 12`, `>> 2`)
while packing `6` uses the low bits (`>> 20`, `>> 10`, `>> 0`). All header
integers are read with the byte order detected from the magic, so the same
fields also apply to little-endian files.

## Output

`cineonkit.cineon.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width` | Image width in pixels |
| `height` | Image height in pixels |
| `channels` | Channel count (`3`) |
| `bits_per_pixel` | Bit depth per channel (`10`) |
| `transfer` | `"log"` or `"linear"` |
| `image_offset` | Byte offset where pixel data begins (`>= 2048`) |
| `eol_padding` | End-of-line padding bytes per scanline |
| `pixels` | Total pixels (`width * height`) |
| `first_row` | First up to 8 pixels of row 0 as `[r, g, b]` lists |
| `picture_crc32` | 8-char lowercase hex CRC-32 of rendered linear 8-bit `RGB24` bytes |

For `transfer == "log"`, 10-bit Kodak printing-density codes are converted to scene-linear `[0.0, 1.0]` using standard Kodak Cineon Log-to-Lin parameters and quantized to 8-bit `RGB24` (no extra display gamma curve).

The conversion is exposed as `cineonkit.cineon.log_to_linear(code)`:

```
linear = (10 ** ((code - 685) * 0.002 / 0.6) - 0.0108) / (1 - 0.0108)
```

Linear channels use `code / 1023`. Values are clamped to `[0, 1]` before the 8-bit quantization.

Invalid headers, unknown magic, inconsistent channel descriptors, unsupported packing/flags, or truncated data raise `CineonError`.

## Layout

- `cineonkit/cineon.py` — Cineon parser and Log-to-Lin converter
- `cineoninfo.py` — CLI entry point printing JSON
- `examples/` — sample `.cin` files
- `tests/` — unit tests

## Running

```
python3 cineoninfo.py examples/slate_linear.cin examples/negative_log.cin
python3 -m unittest discover -s tests
```
