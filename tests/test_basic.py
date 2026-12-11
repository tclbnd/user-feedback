import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from elffuzz.builder import build_sample_elf


class TestBasic(unittest.TestCase):
    def test_inspect_basic_and_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.elf"
            p.write_bytes(build_sample_elf(endian="<", stripped=True))
            r = subprocess.run([sys.executable, "-B", "-m", "elffuzz", "inspect", str(p)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            j = json.loads(r.stdout.strip())
            self.assertTrue(j["ok"])
            self.assertEqual(j["endian"], "lsb")
            self.assertTrue(j["pie"])

            bad = subprocess.run([sys.executable, "-B", "-m", "elffuzz", "unknown"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            self.assertEqual(json.loads(bad.stdout.strip()), {"ok": False, "error": "INVALID"})


if __name__ == "__main__":
    unittest.main()
