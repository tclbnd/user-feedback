"""NIfTI-1 (.nii) neuroimaging volumetric image reader.

Parses the 348-byte NIfTI-1 header of a single-file (``.nii``) volume,
auto-detects byte order from ``sizeof_hdr == 348``, extracts the middle
slice and normalizes it to 8-bit grayscale (or raw RGB24).
"""

import math
import struct
import zlib


class NiftiError(ValueError):
    pass


_HDR_SIZE = 348
_MIN_FILE = 352  # 348-byte header + 4-byte extender block

# NIfTI-1 datatype code -> (name, struct format char, expected bitpix)
_DTYPES = {
    2: ("uint8", "B", 8),
    4: ("int16", "h", 16),
    8: ("int32", "i", 32),
    16: ("float32", "f", 32),
    128: ("rgb24", None, 24),
    256: ("int8", "b", 8),
    512: ("uint16", "H", 16),
}


def _normalize(slice_vals, lo, hi):
    """Linearly map slice values from global [lo, hi] to 0..255 bytes."""
    if hi == lo:
        fill = 0 if lo == 0 else 255
        return bytes([fill]) * len(slice_vals)
    scale = 255.0 / (hi - lo)
    return bytes(max(0, min(255, int(round((v - lo) * scale)))) for v in slice_vals)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise NiftiError("input must be bytes")
    buf = bytes(data)
    if len(buf) < _MIN_FILE:
        raise NiftiError("file too small for a NIfTI-1 single-file header")
    if buf[344:348] != b"n+1\x00":
        raise NiftiError("missing NIfTI-1 single-file magic 'n+1'")

    # Byte order: sizeof_hdr (offset 0) must read as 348 in exactly one order.
    (hdr_le,) = struct.unpack_from("<i", buf, 0)
    (hdr_be,) = struct.unpack_from(">i", buf, 0)
    if hdr_le == _HDR_SIZE:
        en, endian = "<", "le"
    elif hdr_be == _HDR_SIZE:
        en, endian = ">", "be"
    else:
        raise NiftiError("bad sizeof_hdr: cannot determine byte order")

    # Dimensions: dim[0] = ndim, dim[1..ndim] = sizes.
    dim = struct.unpack_from(en + "8h", buf, 40)
    ndim = dim[0]
    if ndim not in (2, 3, 4):
        raise NiftiError("unsupported dimensionality: %d" % ndim)
    shape = list(dim[1:ndim + 1])
    if any(d < 1 for d in shape):
        raise NiftiError("non-positive dimension in header")
    width, height = shape[0], shape[1]
    slices = shape[2] if ndim >= 3 else 1
    frames = shape[3] if ndim == 4 else 1

    # Datatype / bitpix consistency.
    dt_code, bitpix = struct.unpack_from(en + "2h", buf, 70)
    if dt_code not in _DTYPES:
        raise NiftiError("unsupported datatype code: %d" % dt_code)
    dt_name, fmt, want_bitpix = _DTYPES[dt_code]
    if bitpix != want_bitpix:
        raise NiftiError(
            "bitpix %d inconsistent with datatype %s (%d)"
            % (bitpix, dt_name, want_bitpix)
        )

    # Voxel offset (float in header; >= 352 for .nii, larger when a header
    # extension block is present and must be skipped).
    (vox_offset_f,) = struct.unpack_from(en + "f", buf, 108)
    if not math.isfinite(vox_offset_f):
        raise NiftiError("invalid vox_offset")
    vox_offset = int(vox_offset_f)
    if vox_offset < _MIN_FILE:
        raise NiftiError("vox_offset %d too small for single-file .nii" % vox_offset)

    # Linear rescaling: scl_slope == 0 (or non-finite) disables scaling.
    scl_slope, scl_inter = struct.unpack_from(en + "2f", buf, 112)
    scaled = math.isfinite(scl_slope) and scl_slope != 0.0

    nvox = width * height * slices * frames
    npix = width * height
    mid_slice = slices // 2  # at t = 0 for 4D volumes

    if dt_name == "rgb24":
        nbytes = nvox * 3
        if vox_offset + nbytes > len(buf):
            raise NiftiError("truncated voxel data")
        raw = buf[vox_offset:vox_offset + nbytes]
        min_val = float(min(raw))
        max_val = float(max(raw))
        base = mid_slice * npix * 3
        pic = raw[base:base + npix * 3]
        first_row = [list(pic[i:i + 3]) for i in range(0, min(8, npix) * 3, 3)]
    else:
        voxsize = bitpix // 8
        nbytes = nvox * voxsize
        if vox_offset + nbytes > len(buf):
            raise NiftiError("truncated voxel data")
        values = list(struct.unpack_from(en + str(nvox) + fmt, buf, vox_offset))
        if scaled:
            values = [v * scl_slope + scl_inter for v in values]
        min_val = float(min(values))
        max_val = float(max(values))
        base = mid_slice * npix
        slice_vals = values[base:base + npix]
        if dt_name == "uint8" and not scaled:
            pic = bytes(slice_vals)
        else:
            pic = _normalize(slice_vals, min_val, max_val)
        first_row = list(pic[:8])

    return {
        "endian": endian,
        "ndim": ndim,
        "shape": shape,
        "width": width,
        "height": height,
        "slices": slices,
        "datatype": dt_name,
        "vox_offset": vox_offset,
        "scaled": scaled,
        "mid_slice": mid_slice,
        "pixels": npix,
        "min_val": round(min_val, 4),
        "max_val": round(max_val, 4),
        "first_row": first_row,
        "picture_crc32": format(zlib.crc32(pic) & 0xFFFFFFFF, "08x"),
    }
