"""Deluxe Paint Animation (.anm) frame records.

Each record is run-length encoded data the game player applies onto one
persistent 8-bit picture.  A record starts with a four-byte header that the
player skips; the opcodes then follow.

Short opcodes (one byte):

* ``0x01..0x7f``  copy that many literal pixel bytes from the record
* ``0x80..0xff``  skip that many picture positions, leaving them untouched
* ``0x00``        solid run: next byte is the colour, the byte after it the run length
* ``0x80`` alone  extended opcode, see below

Extended opcodes (``0x80`` then a little-endian word whose top two bits are
the kind and whose low 14 bits are the count):

* kind 0  long skip (no record bytes consumed)
* kind 1  reserved: treated as a long skip
* kind 2  long copy of that many literal pixel bytes
* kind 3  solid run of that many pixels, followed by one colour byte

A word with a zero count ends the record.  The palette is stored as
blue/green/red (one unused padding byte per entry).
"""
import zlib


class AnmError(ValueError):
    pass


def decode(pic, rec):
    """Apply one frame record; raises AnmError for records the player rejects."""
    if len(rec) < 7:
        raise AnmError("record is too short")
    size = len(pic)
    p = 4  # skip the four-byte record header
    d = 0

    def read_byte():
        nonlocal p
        if p >= len(rec):
            raise AnmError("record runs out of bytes")
        v = rec[p]
        p += 1
        return v

    def advance(count):
        nonlocal d
        if count > size - d:
            raise AnmError("record writes past the picture")
        d += count

    while True:
        t = read_byte()
        count = t & 0x7F
        high = t >> 7
        if count:
            if high:
                # Skip: the picture keeps whatever was there before.
                advance(count)
            else:
                # Literal copy: the next count bytes are written as pixels.
                if count > len(rec) - p:
                    raise AnmError("record runs out of bytes")
                advance(count)
                pic[d - count:d] = rec[p:p + count]
                p += count
        elif not high:
            # Solid run: colour first, then its length.
            pixel = read_byte()
            run = read_byte()
            advance(run)
            if run:
                pic[d - run:d] = bytes([pixel]) * run
        else:
            # Extended opcode: two kind bits followed by a 14-bit count.
            word = read_byte() | read_byte() << 8
            count = word & 0x3FFF
            if not count:
                break
            kind = word >> 14
            if kind == 2:
                # Long literal copy.
                if count > len(rec) - p:
                    raise AnmError("record runs out of bytes")
                advance(count)
                pic[d - count:d] = rec[p:p + count]
                p += count
            elif kind == 3:
                # Long solid run: count first, then the colour byte.
                pixel = read_byte()
                advance(count)
                pic[d - count:d] = bytes([pixel]) * count
            else:
                # Kind 0 is a long skip; kind 1 is reserved and skipped too.
                advance(count)


def parse(data):
    if len(data) < 16 + 1024 or data[:8] != b"DPANMSEQ":
        raise AnmError("not a Deluxe Paint animation pack")
    w = int.from_bytes(data[8:10], "little")
    h = int.from_bytes(data[10:12], "little")
    count = int.from_bytes(data[12:14], "little")
    if not w or not h:
        raise AnmError("empty picture")
    # Palette entries are blue, green, red plus one padding byte.
    pal = [(data[16 + 4 * k + 2], data[16 + 4 * k + 1], data[16 + 4 * k]) for k in range(256)]
    pos = 16 + 1024
    pic = bytearray(w * h)
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise AnmError("frame table is truncated")
        n = int.from_bytes(data[pos:pos + 4], "little")
        rec = data[pos + 4:pos + 4 + n]
        if len(rec) < n:
            raise AnmError("frame data is truncated")
        pos += 4 + n
        snapshot = bytes(pic)
        try:
            decode(pic, rec)
            ok = True
        except AnmError:
            # A rejected record changes nothing: the picture keeps its prior state.
            pic[:] = snapshot
            ok = False
        rgb = b"".join(bytes(pal[v]) for v in pic)
        frames.append({"ok": ok, "crc32": "%08x" % zlib.crc32(rgb)})
    return {"width": w, "height": h, "frames": frames}
