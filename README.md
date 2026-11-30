# ilbmkit

Amiga IFF `ILBM` (`FORM ILBM`) planar image decoder conforming to the EA IFF 85 and Amiga ILBM (OCS/ECS/AGA) specifications.

## Container Format

Standard big-endian `FORM ILBM` container with IFF chunks:

- Top-level header: `FORM` magic, big-endian `u32` form size, and `ILBM` form type.
- Standard chunks parsed:
  - `BMHD` (20-byte big-endian bitmap header): `width`, `height`, `x`, `y`, `n_planes` (`1..8`), `masking` (`0..3`), `compression` (`0` uncompressed, `1` `ByteRun1`), `pad1`, `transparent_color`, `x_aspect`, `y_aspect`, `page_width`, `page_height`.
  - `CMAP`: RGB palette entries (3 bytes per color).
  - `CAMG` (optional, 4-byte big-endian Amiga viewport mode flags): selects standard display modes including `EHB`, `HAM6`, and `HAM8`.
  - `BODY`: interleaved planar image data.
- Unknown auxiliary chunks (such as `ANNO`) are skipped; trailing bytes beyond the declared `FORM` size are ignored.

## Output

`ilbmkit.ilbm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width` | Image width in pixels |
| `height` | Image height in pixels |
| `n_planes` | Bitplane count (`1..8`) |
| `compression` | `"none"` or `"byterun1"` |
| `masking` | BMHD masking flag (`0..3`) |
| `transparent_color` | `BMHD.transparent_color` integer when `masking == 2`, otherwise `None` |
| `mode` | `"indexed"`, `"ehb"`, `"ham6"`, or `"ham8"` |
| `palette_colors` | Effective palette entry count |
| `pixels` | Total rendered pixels (`width * height`) |
| `first_row` | First up to 8 pixels of row 0 as `[r, g, b]` lists |
| `picture_crc32` | 8-char lowercase hex CRC-32 of rendered `RGB24` bytes |

Invalid headers, missing required chunks, conflicting or unsupported flags/compression, out-of-range palette indices, or truncated payloads raise `IlbmError`.

## Layout

- `ilbmkit/ilbm.py` — decoder implementation
- `ilbminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.ilbm` files
- `tests/` — unit tests

## Running

```
python3 ilbminfo.py examples/checker_uncomp.ilbm examples/sunset_ham6.ilbm
python3 -m unittest discover -s tests
```
