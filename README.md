# makikit

Maki-chan Graphics Version 2 (`MAKI02`, `.mag`) lossless indexed-color image decoder conforming to the public MAKI02 specification.

## File Format (`.mag`)

Native little-endian `.mag` binary image:

- 8-byte signature `b"MAKI02  "` followed by a variable-length ASCII comment field terminated by `0x1A` (`EOF`), then optional separator bytes until the first `0x00` byte marking `header_pos`.
- 32-byte binary header starting at `header_pos` (`hdr_top == 0x00`, `machine_code`, `machine_flags`, `screen_mode`, inclusive bounding coordinates `x1`, `y1`, `x2`, `y2`, and 32-bit offsets relative to `header_pos` for Flag A, Flag B + size, and Pixel stream + size).
- `screen_mode` bit 0 marks 200-line aspect ratio (`aspect_200`); `screen_mode & 0x82` selects 16-color 4bpp (`0x00`) or 256-color 8bpp (`0x80`).
- Palette immediately follows the 32-byte header at `header_pos + 32`: `16` or `256` entries stored as 3-byte **`G, R, B`** triples.
- Decompression uses Flag A (MSB-first bit stream) and Flag B (XOR delta byte stream against the previous scanline's action bytes) to emit 4-byte aligned scanlines (`x1 & ~7 .. x2 | 7` for 4bpp; `x1 & ~3 .. x2 | 3` for 8bpp), expanding each action nibble via the 16-entry `(dx, dy)` 2D copy offset table (`dcode == 0` reads 2 literal bytes from Pixel stream) and cropping to `[x1..x2] × [y1..y2]`.

## Output

`makikit.maki.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width` | Inclusive image width (`x2 - x1 + 1`) |
| `height` | Inclusive image height (`y2 - y1 + 1`) |
| `x1`, `y1`, `x2`, `y2` | Bounding coordinates from the binary header |
| `bpp` | Bits per pixel (`4` or `8`) |
| `colors` | Palette entry count (`16` or `256`) |
| `aspect_200` | Boolean 200-line aspect ratio flag (`bool(screen_mode & 0x01)`) |
| `comment` | Trimmed header comment text before `0x1A` |
| `pixels` | Total output pixels (`width * height`) |
| `first_row` | First up to 8 pixels of row 0 as `[r, g, b]` lists |
| `picture_crc32` | Lowercase 8-digit hex CRC-32 of rendered top-down `RGB24` bytes |

Invalid signatures, missing `0x1A` or `0x00` header markers, unsupported color modes or `MAX` machine flags, inverted bounds, out-of-range offsets/streams, invalid back-references, or truncated payloads raise `MakiError`.

## Layout

- `makikit/maki.py` — `MAKI02` parser and Flag A/B 2D copy decoder
- `makiinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.mag` image files
- `tests/` — unit tests

## Running

```
python3 makiinfo.py examples/sprite_16c.mag examples/scene_256c.mag
python3 -m unittest discover -s tests
```
