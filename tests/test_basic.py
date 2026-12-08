import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "colframe"


class BasicFrameTests(unittest.TestCase):
    def test_roundtrip_mixed_codecs(self):
        tsv = (
            "int:plain\tint:rle\tint:delta\tstr:dict\n"
            "10\t100\t1000\talpha\n"
            "\\N\t100\t1005\tbeta\n"
            "-42\t102\t998\talpha\n"
            "77\t102\t1010\t\\N\n"
        )
        with tempfile.TemporaryDirectory() as td:
            p_in = Path(td) / "in.tsv"
            p_cfr = Path(td) / "out.cfr"
            p_out = Path(td) / "dump.tsv"
            p_in.write_text(tsv, encoding="utf-8")
            r1 = subprocess.run([str(BIN), "encode", str(p_in), str(p_cfr)], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            r2 = subprocess.run([str(BIN), "decode", str(p_cfr), "--dump", str(p_out)], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            info = json.loads(r2.stdout)
            self.assertEqual(info["rows"], 4)
            self.assertEqual(info["cols"], 4)
            self.assertEqual(info["nulls"], 2)
            self.assertEqual(p_out.read_text(encoding="utf-8"), tsv)

    def test_reject_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.cfr"
            bad.write_bytes(b"NOPE" + b"\x00" * 20)
            r = subprocess.run([str(BIN), "decode", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
