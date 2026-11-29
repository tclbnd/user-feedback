# pgxkit

Decoder check for PGX (`.pgx`) JPEG2000 conformance grayscale test images
supporting big-endian (`ML`) and little-endian (`LM`) pixel storage, signed
and unsigned components, and arbitrary bit depths `1..16`. `pgxinfo.py`
normalizes each image into unsigned `GRAY8` (`depth <= 8`) or little-endian
`GRAY16LE` (`9 <= depth <= 16`) pixels and prints one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `order`, `signed`, `depth`, `bpp`, `width`, `height` | parsed PGX header attributes (`bpp` is `8` or `16`) |
| `first_pixel`, `last_pixel` | normalized unsigned integer value of the first and last pixel |
| `picture_crc32` | lower-case hex CRC-32 of the normalized `GRAY8` or `GRAY16LE` pixel buffer |

## Layout

- `pgxkit/pgx.py` – PGX header and pixel normalizer
- `pgxinfo.py` – command line

## Running

    python3 pgxinfo.py examples/gray12_ml.pgx examples/signed10_lm.pgx
    python3 -m unittest discover -s tests
