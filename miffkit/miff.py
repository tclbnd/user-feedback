"""ImageMagick MIFF (.miff) image decoder."""
import zlib


class MiffError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 16:
        raise MiffError("truncated MIFF file")
    data = bytes(data)
    colon = data.find(b":\x1a")
    if colon < 0:
        raise MiffError("missing MIFF header terminator")
    hdr_txt = data[:colon].decode("ascii", errors="replace")
    props = {}
    for tok in hdr_txt.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            props[k.lower()] = v
    if props.get("id") != "ImageMagick":
        raise MiffError("not a MIFF file")
    if props.get("class", "DirectClass") != "DirectClass" or props.get("compression", "None") != "None":
        raise MiffError("only uncompressed 8-bit DirectClass RGB is currently supported")
    if props.get("colorspace", "sRGB") not in ("sRGB", "RGB") or props.get("depth", "8") != "8":
        raise MiffError("only 8-bit RGB DirectClass is currently supported")
    w = int(props["columns"])
    h = int(props["rows"])
    raw = data[colon + 2 : colon + 2 + w * h * 3]
    rgba = bytearray(w * h * 4)
    for i in range(w * h):
        rgba[i * 4 : i * 4 + 3] = raw[i * 3 : i * 3 + 3]
        rgba[i * 4 + 3] = 255
    sc = {
        "width": w,
        "height": h,
        "class": "DirectClass",
        "colorspace": props.get("colorspace", "sRGB"),
        "depth": 8,
        "matte": False,
        "compression": "None",
        "pixels": w * h,
        "first_row": [list(rgba[i * 4 : i * 4 + 4]) for i in range(min(w, 8))],
        "picture_crc32": f"{zlib.crc32(rgba) & 0xFFFFFFFF:08x}",
    }
    return {
        "width": w,
        "height": h,
        "scene_count": 1,
        "scenes": [sc],
        "pixels": sc["pixels"],
        "first_row": sc["first_row"],
        "picture_crc32": sc["picture_crc32"],
    }
