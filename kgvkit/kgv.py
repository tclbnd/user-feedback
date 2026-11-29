"""Kega Game Video (KGV1) frames from a rip pack: RGB555 literals, back references in the frame and copies from the previous frame."""
import struct
import zlib


class KgvError(ValueError):
    pass


def five(v):
    # Widen a 5-bit component to 8 bits by repeating its top bits.
    return (v << 3) | (v >> 2)


def parse(data):
    if data[:8] != b"KGV1PACK":
        raise KgvError("not a KGV1 pack")
    count, = struct.unpack_from("<H", data, 8)
    pos = 10
    frames = []
    w = h = 0
    prev = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise KgvError("frame table is truncated")
        n, = struct.unpack_from("<I", data, pos)
        buf = data[pos + 4:pos + 4 + n]
        pos += 4 + n
        if len(buf) < n:
            raise KgvError("frame is truncated")
        if n < 2:
            frames.append({"state": "error", "width": w, "height": h, "crc32": None})
            continue
        # The stored dimension counts blocks minus one; the picture is one
        # 8-pixel block wider and taller than the raw byte suggests.
        fw, fh = (buf[0] + 1) * 8, (buf[1] + 1) * 8
        if (fw, fh) != (w, h):
            w, h = fw, fh
            prev = (prev + [0] * (w * h))[:w * h]
        maxcnt = w * h
        cur = [0] * maxcnt
        offsets = [-1] * 8
        out = 0
        i, end = 2, len(buf)
        error = False
        while out < maxcnt:
            if end - i < 2:
                error = True
                break
            code = buf[i] | buf[i + 1] << 8
            i += 2
            if not (code & 0x8000):
                # RGB555 literal pixel.
                cur[out] = code
                out += 1
            elif (code & 0xE000) == 0xE000:
                # Copy from the previous frame through an offset slot
                # (top three bits all set).
                slot = (code >> 10) & 7
                cnt = (code & 0x3FF) + 3
                if offsets[slot] < 0:
                    # First use of the slot in this frame carries the
                    # signed 24-bit offset; later uses reuse the stored one.
                    if end - i < 3:
                        error = True
                        break
                    raw = buf[i] | buf[i + 1] << 8 | buf[i + 2] << 16
                    i += 3
                    if raw & 0x800000:
                        raw -= 1 << 24
                    offsets[slot] = raw
                start = out + offsets[slot]
                cnt = min(cnt, maxcnt - out)
                if start < 0 or start + cnt > maxcnt:
                    error = True
                    break
                cur[out:out + cnt] = prev[start:start + cnt]
                out += cnt
            else:
                # Back reference into the frame being decoded.
                dist = code & 0x1FFF
                if not dist or out - dist < 0:
                    error = True
                    break
                if (code & 0xE000) == 0x8000:
                    # Prefix 0x8000: three pixels.
                    cnt = 3
                elif (code & 0xE000) == 0xA000:
                    # Prefix 0xA000: four pixels.
                    cnt = 4
                else:
                    # Prefix 0xC000: at least five pixels; the extra byte
                    # gives the count on top of the four-pixel base.
                    if end - i < 1:
                        error = True
                        break
                    cnt = 4 + buf[i]
                    i += 1
                cnt = min(cnt, maxcnt - out)
                start = out - dist
                for k in range(cnt):
                    cur[out + k] = cur[start + k]
                out += cnt
        if error or out != maxcnt:
            # The codec rejects the frame; the previous good frame stays the
            # reference for what follows.
            frames.append({"state": "error", "width": w, "height": h, "crc32": None})
            continue
        img = b"".join(bytes((five(v >> 10 & 31), five(v >> 5 & 31), five(v & 31))) for v in cur)
        frames.append({"state": "decoded", "width": w, "height": h, "crc32": "%08x" % zlib.crc32(img)})
        prev = cur
    return {"frames": frames}
