# xbinkit

Image decoder and bitmap renderer for XBIN (`.xb`) eXtended BINary text artwork
files. `xbininfo.py` parses the XBIN header, optional 6-bit VGA palette,
optional custom bitmap font, and raw or 4-mode compressed character cells,
renders a top-down RGB24 bitmap, and prints one JSON summary per file.

## File layout

Standard 11-byte XBIN header (`XBIN\x1a`, `width` cols `u16le`, `height` rows
`u16le`, `font_height` `u8`, `flags` `u8`), followed by optional 48-byte 6-bit
palette (`flags & 1`), optional `256 * font_height`-byte font (`flags & 2`),
and either raw `(char, attr)` pairs or XBIN compressed packets (`flags & 4`).

## Output

| field | meaning |
|---|---|
| `cols`, `rows`, `font_height`, `width`, `height`, `compressed` | decoded geometry and mode |
| `picture_crc32` | lower-case hex CRC-32 of the rendered RGB24 bitmap (`width * height * 3` bytes) |

## Layout

- `xbinkit/font.py` – default 8x8 CGA and 8x16 VGA fonts and 16-color CGA palette
- `xbinkit/xbin.py` – XBIN parser and renderer
- `xbininfo.py` – command line

## Running

    python3 xbininfo.py examples/banner_raw.xb examples/ansi_packed.xb
    python3 -m unittest discover -s tests
