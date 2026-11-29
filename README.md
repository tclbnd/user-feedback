# viffkit

Decoder for Khoros VIFF (`.xv`) scientific raster images supporting big-endian
and little-endian machine orders, 1-bit / 8-bit / 16-bit / 32-bit / float32
storage types, band-sequential multi-band layouts (`1..4` bands), and planar
color lookup tables. `viffinfo.py` normalizes each image to `RGBA32` and prints
one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `width`, `height`, `endian`, `bands`, `storage_type`, `has_colormap` | parsed VIFF 1024-byte header attributes (`endian` is `"BE"` or `"LE"`) |
| `pixels` | `width * height` |
| `first_row` | up to 8 leading `[R, G, B, A]` pixels from row 0 |
| `picture_crc32` | lower-case 8-hex-digit CRC-32 of row-major `RGBA32` bytes (non-byte unmapped bands linearly normalized to `0..255`; 2-band treated as grayscale + alpha) |

## Layout

- `viffkit/viff.py` – Khoros VIFF 1024-byte header, colormap, and multi-band decoder
- `viffinfo.py` – command line

## Running

    python3 -B viffinfo.py examples/rgb_be.xv examples/pal_le.xv
    python3 -m unittest discover -s tests
