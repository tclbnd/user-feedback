# niftikit

NIfTI-1 single-file (`.nii`) volumetric neuroimaging parser and middle-slice normalizer.

## Output

`niftikit.nifti.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `endian` | `"le"` or `"be"` auto-detected from `sizeof_hdr == 348` |
| `ndim` | Dimensionality (`2`, `3`, or `4`) |
| `shape` | `[dim[1], ..., dim[ndim]]` |
| `width` / `height` / `slices` | `dim[1]`, `dim[2]`, and `dim[3]` (`1` if 2D) |
| `datatype` | `"uint8"`, `"int8"`, `"int16"`, `"uint16"`, `"int32"`, `"float32"`, or `"rgb24"` |
| `vox_offset` | Integer byte offset to voxel data (`>= 352`) |
| `scaled` | `True` when `scl_slope` is finite and non-zero |
| `mid_slice` | Extracted slice index `slices // 2` (at `t = 0` for 4D) |
| `pixels` | `width * height` |
| `min_val` / `max_val` | Global min/max voxel value across the entire volume after scaling, rounded to 4 decimals |
| `first_row` | First up to 8 pixels of `mid_slice` (`int` for grayscale, `[r,g,b]` for `rgb24`) |
| `picture_crc32` | Hex CRC-32 of `mid_slice` bytes (8-bit normalized grayscale or raw RGB24) |

For grayscale volumes (except unscaled `uint8`), pixels are linearly normalized using the global `[min_val, max_val]` to `0..255` (`0` if constant zero, `255` if constant non-zero). Invalid headers, non-`n+1` magic, bitpix mismatch, or truncated payloads raise `NiftiError`.

## Layout

- `niftikit/nifti.py` — parser implementation
- `niftiinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.nii` files
- `tests/` — unit tests

## Running

```
python3 niftiinfo.py examples/brain_i16_le.nii examples/atlas_f32_be.nii
python3 -m unittest discover -s tests
```
