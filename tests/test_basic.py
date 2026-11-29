import struct
import unittest
import zlib

from vmnckit.vmnc import VmncError, parse


def pack(w, h, bpp, frames, pal=None):
    hdr = b"VMNCSEQ\0" + struct.pack("<HHBBH", w, h, bpp, 0, len(frames))
    if bpp == 8:
        hdr += pal if pal is not None else bytes(768)
    return hdr + b"".join(struct.pack("<I", len(f)) + f for f in frames)


def chunk(dx, dy, rw, rh, enc, payload=b""):
    return struct.pack(">HHHHI", dx, dy, rw, rh, enc) + payload


def packet(*chunks):
    return b"\0\0" + struct.pack(">H", len(chunks)) + b"".join(chunks)


def wmvi(depth, bpp, bigendian):
    return chunk(0, 0, 0, 0, 0x574D5669,
                 bytes([depth, bpp, bigendian]) + bytes(13))


def rgb555(v):
    r, g, b = (v >> 10) & 0x1F, (v >> 5) & 0x1F, v & 0x1F
    return bytes(((r << 3) | (r >> 2), (g << 3) | (g >> 2), (b << 3) | (b >> 2)))


class BasicTests(unittest.TestCase):
    def test_raw_8bit(self):
        pal = bytes([0, 0, 0, 100, 150, 200] + [0] * (768 - 6))
        # 1 chunk: dx=0, dy=0, w=2, h=2, enc=0 (raw), 4 pixels = index 1
        pkt = struct.pack(">HH", 0, 1) + struct.pack(">HHHHI", 0, 0, 2, 2, 0) + bytes([1, 1, 1, 1])
        out = parse(pack(2, 2, 8, [pkt], pal))
        self.assertEqual(out["frames"], [{"ok": True, "crc32": "%08x" % zlib.crc32(bytes([100, 150, 200]) * 4)}])

    def test_bad_magic(self):
        with self.assertRaises(VmncError):
            parse(b"NOTVMNC!" + bytes(20))


class HextileTests(unittest.TestCase):
    PAL = bytes([(i * 37 + 11) & 0xFF for i in range(768)])

    def test_subrect_dimensions_are_encoded_minus_one(self):
        # 4x4 tile: bg=1, fg=2, one subrect xy=(0,0), wh=0x00 -> real size 1x1
        body = bytes([0x0E, 1, 2, 1, 0x00, 0x00])
        pkt = packet(chunk(0, 0, 4, 4, 5, body))
        out = parse(pack(4, 4, 8, [pkt], self.PAL))
        pic = [1] * 16
        pic[0] = 2
        expect = b"".join(bytes(self.PAL[3 * v:3 * v + 3]) for v in pic)
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(expect))

    def test_colors_persist_across_tiles_and_bkg_is_sticky(self):
        # frame 0 fills both 16-wide tiles with index 9 via raw
        raw0 = packet(chunk(0, 0, 32, 4, 0, bytes([9]) * 128))
        # frame 1: tile 0 BKG|FG|SUB (bg=1, fg=2, 1x1 subrect);
        #          tile 1 SUB only -> keeps its old background, reuses fg=2
        t0 = bytes([0x0E, 1, 2, 1, 0x00, 0x00])
        t1 = bytes([0x08, 1, 0x00, 0x00])
        hext = packet(chunk(0, 0, 32, 4, 5, t0 + t1))
        out = parse(pack(32, 4, 8, [raw0, hext], self.PAL))
        pic = [9] * 128
        for y in range(4):
            for x in range(16):
                pic[y * 32 + x] = 1
        pic[0] = 2                       # tile 0 subrect (fg)
        pic[16] = 2                      # tile 1 subrect reusing persisted fg
        expect = b"".join(bytes(self.PAL[3 * v:3 * v + 3]) for v in pic)
        self.assertEqual([f["ok"] for f in out["frames"]], [True, True])
        self.assertEqual(out["frames"][1]["crc32"], "%08x" % zlib.crc32(expect))

    def test_colored_subrect_and_plus_one_size(self):
        # single 16x16 tile, CLR|SUB: colored rect fg=3 at (2,2), wh=0x33 -> 4x4
        body = bytes([0x18, 1, 3, 0x22, 0x33])
        pkt = packet(chunk(0, 0, 16, 16, 5, body))
        out = parse(pack(16, 16, 8, [pkt], self.PAL))
        pic = [0] * 256
        for y in range(2, 6):
            for x in range(2, 6):
                pic[y * 16 + x] = 3
        expect = b"".join(bytes(self.PAL[3 * v:3 * v + 3]) for v in pic)
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(expect))


class EndianTests(unittest.TestCase):
    def test_big_endian_16bit_raw_and_hextile(self):
        bg = struct.pack(">H", 0x3DEF)
        raw_px = struct.pack(">H", 0x1234)
        f0 = packet(wmvi(16, 16, 1), chunk(0, 0, 1, 1, 0, raw_px))
        f1 = packet(chunk(0, 0, 1, 1, 5, bytes([0x02]) + bg))
        out = parse(pack(1, 1, 16, [f0, f1]))
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(rgb555(0x1234)))
        self.assertEqual(out["frames"][1]["crc32"], "%08x" % zlib.crc32(rgb555(0x3DEF)))

    def test_big_endian_32bit_raw(self):
        px = bytes([0x11, 0x22, 0x33, 0x44])
        pkt = packet(wmvi(32, 32, 1), chunk(0, 0, 1, 1, 0, px))
        out = parse(pack(1, 1, 32, [pkt]))
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes([0x22, 0x33, 0x44])))

    def test_little_endian_still_default(self):
        px = struct.pack("<H", 0x1234)
        pkt = packet(chunk(0, 0, 1, 1, 0, px))
        out = parse(pack(1, 1, 16, [pkt]))
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(rgb555(0x1234)))


class CursorTests(unittest.TestCase):
    def _cursor_stream(self):
        bg = struct.pack(">H", 0x3DEF)
        bits = [0xFFFF, 0x0000, 0x0000, 0xFFFF]
        colors = [0x7C00, 0x03E0, 0x001F, 0x7FFF]
        wmvd_payload = bytes(2) + b"".join(struct.pack(">H", v) for v in bits + colors)
        f0 = packet(
            wmvi(16, 16, 1),
            chunk(0, 0, 8, 8, 5, bytes([0x02]) + bg),
            chunk(1, 1, 2, 2, 0x574D5664, wmvd_payload),
            chunk(3, 3, 0, 0, 0x574D5666),
        )
        # cursor moves; no screen update in this frame
        f1 = packet(chunk(6, 6, 0, 0, 0x574D5666))
        return parse(pack(8, 8, 16, [f0, f1]))

    def test_hotspot_xor_blend_and_no_ghost(self):
        out = self._cursor_stream()
        self.assertEqual([f["ok"] for f in out["frames"]], [True, True])
        bg = 0x3DEF

        def frame_crc(hotspot_x, hotspot_y):
            pic = [bg] * 64
            left, top = hotspot_x - 1, hotspot_y - 1
            bits = [0xFFFF, 0, 0, 0xFFFF]
            colors = [0x7C00, 0x03E0, 0x001F, 0x7FFF]
            for j in range(2):
                for i in range(2):
                    idx = (top + j) * 8 + (left + i)
                    pic[idx] = (pic[idx] & bits[j * 2 + i]) ^ colors[j * 2 + i]
            return "%08x" % zlib.crc32(b"".join(rgb555(v) for v in pic))

        self.assertEqual(out["frames"][0]["crc32"], frame_crc(3, 3))
        self.assertEqual(out["frames"][1]["crc32"], frame_crc(6, 6))
        # moving the cursor with no screen chunk must not leave a trail
        self.assertNotEqual(out["frames"][1]["crc32"], out["frames"][0]["crc32"])


if __name__ == "__main__":
    unittest.main()
