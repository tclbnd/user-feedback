import struct
import unittest
import zlib

from vmnckit.vmnc import VmncError, parse


def pack(w, h, bpp, frames, pal=None):
    hdr = b"VMNCSEQ\0" + struct.pack("<HHBBH", w, h, bpp, 0, len(frames))
    if bpp == 8:
        hdr += pal if pal is not None else bytes(768)
    return hdr + b"".join(struct.pack("<I", len(f)) + f for f in frames)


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


if __name__ == "__main__":
    unittest.main()
