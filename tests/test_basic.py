import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "lsmkv"


class BasicLsmTests(unittest.TestCase):
    def test_put_get_del_flush(self):
        wl = "PUT a 1\nPUT b 2\nGET a\nFLUSH\nDEL a\nGET a\nGET b\n"
        with tempfile.TemporaryDirectory() as td:
            wp = Path(td) / "wl.txt"
            db = Path(td) / "db"
            wp.write_text(wl, encoding="utf-8")
            r = subprocess.run([str(BIN), "run", str(wp), str(db)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertEqual(d["reads"], ["1", None, "2"])
            self.assertEqual(d["live_keys"], 1)

    def test_atomic_batch_commit(self):
        wl = "BATCH_BEGIN\nPUT x 10\nPUT y 20\nBATCH_COMMIT\nGET x\nGET y\n"
        with tempfile.TemporaryDirectory() as td:
            wp = Path(td) / "wl.txt"
            db = Path(td) / "db"
            wp.write_text(wl, encoding="utf-8")
            r = subprocess.run([str(BIN), "run", str(wp), str(db)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.loads(r.stdout)["reads"], ["10", "20"])


if __name__ == "__main__":
    unittest.main()
