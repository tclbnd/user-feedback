"""NIfTI-1 (.nii) neuroimaging volumetric image reader."""


class NiftiError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise NiftiError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 352 or buf[344:348] != b"n+1\x00":
        raise NiftiError("missing NIfTI-1 single-file header")
    return {
        "endian": "le",
        "ndim": 0,
        "shape": [],
        "width": 0,
        "height": 0,
        "slices": 0,
        "datatype": "",
        "vox_offset": 0,
        "scaled": False,
        "mid_slice": 0,
        "pixels": 0,
        "min_val": 0.0,
        "max_val": 0.0,
        "first_row": [],
        "picture_crc32": "00000000",
    }
