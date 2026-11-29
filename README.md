# pgxkit

Decoder for PGX (`.pgx`) JPEG2000 conformance grayscale test images, following
the component-image container defined by ISO/IEC 15444-4. It supports
big-endian (`ML`) and little-endian (`LM`) pixel storage, signed and unsigned
components, and arbitrary bit depths `1..16`. `pgxinfo.py` normalizes each
image into unsigned `GRAY8` (`depth <= 8`) or little-endian `GRAY16LE`
(`9 <= depth <= 16`) pixels and prints one JSON summary per file.

## Format handling

- The five-field header (`PG`, `ML`/`LM`, sign, depth, width, height) may use
  any run of horizontal whitespace between fields, an attached (`+12`) or
  detached (`- 12`) sign, an omitted sign (treated as unsigned), and LF, CRLF
  or lone CR line endings.
- Samples of depth `<= 8` use one byte, wider samples use two bytes in the
  declared byte order. Only the low `depth` bits of each container are
  significant; any extra high bits are masked off.
- Signed samples are re-mapped from `[-2**(depth-1), 2**(depth-1)-1]` to
  `[0, 2**depth-1]` by adding `2**(depth-1)`. The unsigned result is then
  left-aligned in the `GRAY8`/`GRAY16LE` container by shifting left
  `(container_bits - depth)` bits, so the component's full scale spans the
  container range and the normalized raster is independent of both byte order
  and precision.
- Malformed headers, out-of-range depths/dimensions, truncated payloads and
  trailing bytes raise `PgxError`.

## Output

| field | meaning |
|---|---|
| `order`, `signed`, `depth`, `bpp`, `width`, `height` | parsed PGX header attributes (`bpp` is `8` or `16`) |
| `first_pixel`, `last_pixel` | normalized unsigned integer value of the first and last pixel |
| `picture_crc32` | lower-case hex CRC-32 of the normalized `GRAY8` or `GRAY16LE` pixel buffer |

## Layout

- `pgxkit/pgx.py` – PGX header parser and pixel normalizer
- `pgxinfo.py` – command line
- `tests/test_pgx.py` – unit tests

## Running

    python3 pgxinfo.py examples/gray12_ml.pgx examples/signed10_lm.pgx
    python3 -m unittest discover -s tests
