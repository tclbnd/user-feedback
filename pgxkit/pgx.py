"""PGX (.pgx): JPEG2000 conformance grayscale image decoder."""
import struct
import zlib


class PgxError(ValueError):
    pass


def parse(data):
    nl = data.find(b"\n")
    if nl < 0:
        raise PgxError("missing PGX header newline")
    header = data[:nl].decode("ascii", errors="strict").strip().split()
    if len(header) != 5 or header[0] != "PG" or header[1] != "ML":
        raise PgxError("only PG ML 5-token headers are supported")
    sign_tok = header[2]
    if sign_tok.startswith("+"):
        signed = False
        depth = int(sign_tok[1:])
    elif sign_tok.startswith("-"):
        signed = True
        depth = int(sign_tok[1:])
    else:
        signed = False
        depth = int(sign_tok)
    width = int(header[3])
    height = int(header[4])
    if width <= 0 or height <= 0 or depth not in (8, 16):
        raise PgxError("only 8-bit and 16-bit PGX depths are supported")
    raw = data[nl + 1:]
    need = width * height * (depth // 8)
    if len(raw) < need:
        raise PgxError("truncated PGX pixel payload")
    raw = raw[:need]
    if depth == 8:
        first, last = raw[0], raw[-1]
        pix = raw
    else:
        vals = [struct.unpack_from(">H", raw, i * 2)[0] for i in range(width * height)]
        first, last = vals[0], vals[-1]
        pix = b"".join(struct.pack("<H", v) for v in vals)
    return {
        "order": "ML",
        "signed": signed,
        "depth": depth,
        "bpp": depth,
        "width": width,
        "height": height,
        "first_pixel": first,
        "last_pixel": last,
        "picture_crc32": "%08x" % zlib.crc32(pix),
    }
