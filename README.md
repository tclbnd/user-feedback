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

## Decoding semantics

- **Chunk alignment**: every chunk header is `ID + u32BE size`; odd-sized payloads are followed by one pad byte and the walker stays word-aligned. Chunks beyond the declared `FORM` size are ignored; a declared `FORM`/chunk size that overruns the file or the `FORM` raises `IlbmError`.
- **Scan lines**: each plane row is `row_bytes = ceil(width / 8)` bytes; scan lines are interleaved as `row y -> plane 0 .. plane n_planes-1`. Only the real `width` bits of the last byte are read, so odd widths (e.g. 10 or 13 px) do not shift or bleed.
- **`ByteRun1`**: the whole `BODY` is one PackBits-style stream (literal packets `n+1` bytes for opcode `0..127`; RLE repeats for opcode `129..255` with count `257-opcode`; `0x80` is a no-op). Truncated runs raise; the decompressed length must cover the planar payload.
- **Masking** (`BMHD.masking`):
  - `0` — no mask;
  - `1` — a mask plane is stored as one extra plane after the colour planes of **each** scan line (a set bit = opaque); it is accounted for in the BODY stride and size;
  - `2` — `BMHD.transparent_color` is the transparent colour index and is returned as `transparent_color`;
  - `3` (lasso) is accepted and reported.
- **Modes** (from `CAMG`, big-endian u32 flags):
  - no `HAM`/`EHB` bit → `"indexed"` with direct CMAP lookup (indices past the CMAP raise);
  - `EHB` bit `0x0080` with 6 planes → `"ehb"`: indices `0..31` use CMAP entries directly, indices `32..63` use `(index & 31)` with every 8-bit channel shifted right by one (half brightness);
  - `HAM` bit `0x0800` with 6 planes → `"ham6"`: 6-bit code = 2-bit command (`00` direct CMAP low nibble, `01/10/11` modify R/G/B) + 4-bit data expanded as `(v << 4) | v`;
  - `HAM` bit with 8 planes → `"ham8"`: 8-bit code = 2-bit command + 6-bit data expanded as `(v << 2) | (v >> 4)`;
  - HAM/EHB combinations or plane counts that do not match the mode raise `IlbmError`.
  - The HAM hold colour restarts from CMAP entry `0` at the start of every scan line.
- `picture_crc32` is the CRC-32 (lowercase hex) of the concatenated rendered `RGB24` scan lines in row-major order; `first_row` holds the first up to 8 pixels of row 0 as `[r, g, b]` lists.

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
