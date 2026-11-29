# spickit

Softimage PIC (`.pic`) raster image decoder supporting chained multi-packet
channel layouts (`R`/`G`/`B`/`A`), uncompressed and mixed-RLE scanlines
(including 16-bit extended repeat runs). `spicinfo.py` outputs one JSON
summary per file.

## Output

| field | meaning |
|---|---|
| `width`, `height`, `fields` | parsed Softimage PIC header fields |
| `packet_count` | number of chained channel packets in header |
| `has_alpha` | `true` if any channel packet supplies alpha (`0x10`) |
| `pixels` | `width * height` |
| `first_row` | up to 8 leading `[R, G, B, A]` pixels from row 0 |
| `picture_crc32` | lower-case 8-hex-digit CRC-32 of row-major `RGBA32` bytes (missing alpha defaults to `255`) |

## Layout

- `spickit/spic.py` – Softimage PIC header, channel-chain, and mixed-RLE decoder
- `spicinfo.py` – command line

## Running

    python3 -B spicinfo.py examples/rgb_raw.pic examples/rgba_chained_rle.pic
    python3 -m unittest discover -s tests
