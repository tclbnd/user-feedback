import json, subprocess, tempfile, unittest
from pathlib import Path


class BasicImgChunkTest(unittest.TestCase):
    def _roundtrip(self, w, h, ct, raw, plte=None):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "in.raw").write_bytes(raw)
            cmd = ["./imgchunk", "encode", str(w), str(h), str(ct), str(d / "in.raw"), str(d / "out.pnx")]
            if plte is not None:
                (d / "p.bin").write_bytes(plte)
                cmd += ["--plte", str(d / "p.bin")]
            r1 = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            r2 = subprocess.run(["./imgchunk", "decode", str(d / "out.pnx"), "--dump", str(d / "out.raw")], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            info = json.loads(r2.stdout)
            self.assertTrue(info["ok"])
            self.assertEqual((d / "out.raw").read_bytes(), raw)

    def test_gray_roundtrip(self):
        self._roundtrip(8, 6, 0, bytes((i * 13) & 255 for i in range(48)))

    def test_rgb_roundtrip(self):
        self._roundtrip(7, 5, 2, bytes((i * 29 + 3) & 255 for i in range(7 * 5 * 3)))

    def test_indexed_roundtrip(self):
        plte = bytes([0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255])
        self._roundtrip(6, 4, 3, bytes(i % 4 for i in range(24)), plte=plte)

    def test_rgba_roundtrip(self):
        self._roundtrip(9, 7, 6, bytes((i * 7) & 255 for i in range(9 * 7 * 4)))

    def test_bad_magic_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.pnx"
            p.write_bytes(b"NOPE1234")
            r = subprocess.run(["./imgchunk", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
