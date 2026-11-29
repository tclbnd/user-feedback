# halokit

Dr. Halo CUT + PAL indexed RLE raster image decoder producing `RGB24` output.
`haloinfo.py` parses `HALO` bundles (paired `.cut` image + optional `.pal`
palette) and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 4 | `HALO` |
| 4 | `cut_len` (`u32` little-endian) followed by standard Dr. Halo `.cut` bytes |
| 4 | `pal_len` (`u32` little-endian) followed by standard Dr. Halo `.pal` bytes (`0` uses identity grayscale `0..255`) |

## Output

| field | meaning |
|---|---|
| `width`, `height` | parsed CUT dimensions |
| `has_palette` | `true` when `pal_len > 0` |
| `pixels` | `width * height` |
| `first_row` | up to 8 leading `[R, G, B]` pixels from row 0 |
| `picture_crc32` | lower-case 8-hex-digit CRC-32 of row-major `RGB24` bytes |

## Layout

- `halokit/halo.py` – Dr. Halo CUT scanline RLE and PAL block-aligned palette decoder
- `haloinfo.py` – command line

## Running

    python3 -B haloinfo.py examples/gray_cut.halo examples/color_256pal.halo
    python3 -m unittest discover -s tests
