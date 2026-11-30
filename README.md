# wpgkit

Decoder for WordPerfect Graphics WPG1 (`.wpg`) raster bitmaps supporting
variable-length record headers (`1`/`3`/`5`-byte sizes), Color Map (`0x0E`),
Bitmap Type 1 (`0x0B`) and Type 2 (`0x14`), `1`/`2`/`4`/`8`-bit packed pixels,
and WPG 4-branch RLE (literals, byte repeat, `0xFF` run, and scanline repeat).
`wpginfo.py` renders to `RGB24` and prints one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `width`, `height`, `bpp`, `record_type`, `records` | parsed bitmap dimensions, bit depth (`1`/`2`/`4`/`8`), bitmap record type (`11` or `20`), and total records read up to End WPG |
| `pixels` | `width * height` |
| `first_row` | up to 8 leading `[R, G, B]` pixels from row 0 |
| `picture_crc32` | lower-case 8-hex-digit CRC-32 of row-major `RGB24` bytes |

## Layout

- `wpgkit/tables.py` – default WPG1 palette
- `wpgkit/wpg.py` – WPG1 header, record stream, RLE, and pixel decoder
- `wpginfo.py` – command line

## Running

    python3 -B wpginfo.py examples/bmp1_4bit.wpg examples/bmp2_8bit_pal.wpg
    python3 -m unittest discover -s tests
