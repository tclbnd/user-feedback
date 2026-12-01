"""ImageMagick MIFF (.miff) image decoder."""
import zlib

_WS = b" \t\r\n\f\v"


class MiffError(ValueError):
    pass


def _read_braced(text, start):
    """Return (contents, index after the closing brace) for text[start] == '{'."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i], i + 1
        i += 1
    raise MiffError("unterminated {...} in MIFF header")


def _parse_properties(text):
    """Parse MIFF ``key=value`` header text.

    Whitespace separates tokens, ``{...}`` groups may appear as standalone
    comments or as (possibly nested) property values and may contain spaces
    and colons.
    """
    props = {}
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        if text[i] == "{":
            # A bare {...} group is a comment; ignore it.
            _, i = _read_braced(text, i)
            continue
        start = i
        while i < n and not text[i].isspace() and text[i] not in "={":
            i += 1
        key = text[start:i]
        if i < n and text[i] == "=":
            i += 1
            if i < n and text[i] == "{":
                value, i = _read_braced(text, i)
            else:
                pieces = []
                while i < n and not text[i].isspace():
                    if text[i] == "{":
                        part, i = _read_braced(text, i)
                        pieces.append(part)
                    else:
                        pieces.append(text[i])
                        i += 1
                value = "".join(pieces)
            if key:
                props[key.lower()] = value
    return props


def _find_header_end(data, start):
    """Find the colon of the ``\\f\\n:\\x1a`` header terminator.

    Braced groups are skipped so a comment or value containing ``:`` cannot be
    mistaken for the end of the header.
    """
    depth = 0
    i = start
    n = len(data)
    while i < n - 1:
        c = data[i]
        if c == 0x7B:  # {
            depth += 1
        elif c == 0x7D:  # }
            if depth:
                depth -= 1
        elif depth == 0 and c == 0x3A and data[i + 1] == 0x1A:  # :\x1a
            return i
        i += 1
    raise MiffError("missing MIFF header terminator")


def _int_prop(props, name, default=None):
    if name not in props:
        if default is None:
            raise MiffError("missing MIFF header field: %s" % name)
        return default
    try:
        return int(props[name], 10)
    except (TypeError, ValueError):
        raise MiffError("invalid integer for MIFF header field %s" % name) from None


def _bool_prop(props, name, default=False):
    if name not in props:
        return default
    value = props[name].strip().lower()
    if value in ("true", "1", "yes", "on"):
        return True
    if value in ("false", "0", "no", "off", ""):
        return False
    raise MiffError("invalid boolean for MIFF header field %s" % name)


def _sample(data, pos, sample_bytes):
    """Read one big-endian sample, scaled to 0..255."""
    if sample_bytes == 1:
        return data[pos]
    return (data[pos] << 8 | data[pos + 1]) >> 8


def _decode_packet(data, pos, class_name, index_bytes, palette, sample_bytes,
                   colorspace, matte):
    """Decode one MIFF pixel packet into an (R, G, B, A) tuple."""
    if class_name == "PseudoClass":
        if index_bytes == 1:
            index = data[pos]
            pos += 1
        else:
            index = (data[pos] << 8) | data[pos + 1]
            pos += 2
        if index >= len(palette):
            raise MiffError("PseudoClass palette index out of range")
        red, green, blue = palette[index]
        if matte:
            alpha = _sample(data, pos, sample_bytes)
            pos += sample_bytes
        else:
            alpha = 255
        return (red, green, blue, alpha), pos

    if colorspace in ("srgb", "rgb"):
        red = _sample(data, pos, sample_bytes)
        pos += sample_bytes
        green = _sample(data, pos, sample_bytes)
        pos += sample_bytes
        blue = _sample(data, pos, sample_bytes)
        pos += sample_bytes
    elif colorspace in ("gray", "grey"):
        red = _sample(data, pos, sample_bytes)
        pos += sample_bytes
        green = blue = red
    else:  # CMYK
        cyan = _sample(data, pos, sample_bytes)
        pos += sample_bytes
        magenta = _sample(data, pos, sample_bytes)
        pos += sample_bytes
        yellow = _sample(data, pos, sample_bytes)
        pos += sample_bytes
        black = _sample(data, pos, sample_bytes)
        pos += sample_bytes
        # ImageMagick's standard CMYK -> RGB transform: (1 - c) * (1 - k).
        red = ((255 - cyan) * (255 - black) + 127) // 255
        green = ((255 - magenta) * (255 - black) + 127) // 255
        blue = ((255 - yellow) * (255 - black) + 127) // 255

    if matte:
        alpha = _sample(data, pos, sample_bytes)
        pos += sample_bytes
    else:
        alpha = 255
    return (red, green, blue, alpha), pos


def _decode_scene(data, props, pos):
    """Decode one image starting at *pos*, returning (scene, next position)."""
    class_raw = props.get("class", "DirectClass")
    if class_raw.lower() == "pseudoclass":
        class_name = "PseudoClass"
    elif class_raw.lower() == "directclass":
        class_name = "DirectClass"
    else:
        raise MiffError("unsupported MIFF class: %s" % class_raw)

    compression_raw = props.get("compression", "None")
    if compression_raw.lower() == "rle":
        compression = "RLE"
    elif compression_raw.lower() in ("none", ""):
        compression = "None"
    else:
        raise MiffError("unsupported MIFF compression: %s" % compression_raw)

    colorspace_raw = props.get("colorspace", "sRGB")
    colorspace = colorspace_raw.strip().lower()
    if colorspace == "rgb":
        colorspace = "srgb"
    if colorspace not in ("srgb", "gray", "grey", "cmyk"):
        raise MiffError("unsupported MIFF colorspace: %s" % colorspace_raw)

    depth = _int_prop(props, "depth", 8)
    if depth not in (8, 16):
        raise MiffError("unsupported MIFF depth: %s" % depth)
    sample_bytes = depth // 8

    matte = _bool_prop(props, "matte", False)
    if not matte and "alpha-trait" in props:
        matte = props["alpha-trait"].strip().lower() not in ("", "undefined", "none")

    width = _int_prop(props, "columns")
    height = _int_prop(props, "rows")
    if width <= 0 or height <= 0:
        raise MiffError("invalid MIFF image dimensions")
    total = width * height
    if total > 100_000_000:
        raise MiffError("MIFF image is too large")

    palette = None
    index_bytes = 0
    if class_name == "PseudoClass":
        colors = _int_prop(props, "colors")
        if colors <= 0 or colors > 65536:
            raise MiffError("invalid MIFF palette size")
        # MIFF colormap entries are always 8-bit RGB triples, regardless of
        # the image depth (see coders/miff.c in ImageMagick).
        palette_bytes = colors * 3
        if pos + palette_bytes > len(data):
            raise MiffError("truncated MIFF palette")
        palette = []
        for _ in range(colors):
            palette.append((data[pos], data[pos + 1], data[pos + 2]))
            pos += 3
        # Palette indexes are one byte for up to 256 colours and an unsigned
        # big-endian short otherwise.
        index_bytes = 2 if colors > 256 else 1
        pixel_size = index_bytes + (sample_bytes if matte else 0)
    else:
        if colorspace in ("gray", "grey"):
            channels = 1
        elif colorspace == "cmyk":
            channels = 4
        else:
            channels = 3
        pixel_size = channels * sample_bytes + (sample_bytes if matte else 0)

    rgba = bytearray()
    if compression == "None":
        if pos + total * pixel_size > len(data):
            raise MiffError("truncated MIFF pixel data")
        for _ in range(total):
            packet, pos = _decode_packet(
                data, pos, class_name, index_bytes, palette, sample_bytes,
                colorspace, matte)
            rgba.extend(packet)
    else:
        decoded = 0
        while decoded < total:
            if pos + pixel_size + 1 > len(data):
                raise MiffError("truncated MIFF RLE data")
            packet, pos = _decode_packet(
                data, pos, class_name, index_bytes, palette, sample_bytes,
                colorspace, matte)
            repeat = data[pos]
            pos += 1
            run = repeat + 1
            if decoded + run > total:
                raise MiffError("MIFF RLE run exceeds image size")
            rgba.extend(packet * run)
            decoded += run

    scene = {
        "width": width,
        "height": height,
        "class": class_name,
        "colorspace": colorspace_raw,
        "depth": depth,
        "matte": matte,
        "compression": compression,
        "pixels": total,
        "first_row": [list(rgba[i * 4 : i * 4 + 4]) for i in range(min(width, 8))],
        "picture_crc32": f"{zlib.crc32(rgba) & 0xFFFFFFFF:08x}",
    }
    return scene, pos


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        raise MiffError("truncated MIFF file")
    data = bytes(data)

    scenes = []
    pos = 0
    n = len(data)
    while True:
        while pos < n and data[pos] in _WS:
            pos += 1
        if pos >= n:
            break
        colon = _find_header_end(data, pos)
        props = _parse_properties(data[pos:colon].decode("latin-1"))
        if props.get("id") != "ImageMagick":
            raise MiffError("not a MIFF file")
        scene, pos = _decode_scene(data, props, colon + 2)
        scenes.append(scene)

    if not scenes:
        raise MiffError("no images found in MIFF file")

    first = scenes[0]
    return {
        "width": first["width"],
        "height": first["height"],
        "scene_count": len(scenes),
        "scenes": scenes,
        "pixels": first["pixels"],
        "first_row": first["first_row"],
        "picture_crc32": first["picture_crc32"],
    }
