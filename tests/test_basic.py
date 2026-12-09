import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasic(unittest.TestCase):
    def test_single_patch_ndjson(self):
        body = '{"ch":0,"chunk":"intro\\n<<<<<<< SEARCH\\nold\\n=======\\nnew\\n>>>>>>> REPLACE\\noutro\\n"}\n'
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.rpc"
            p.write_text(body, encoding="utf-8")
            r = subprocess.run([str(ROOT / "ndjsonrpc"), "parse", str(p), "4096"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["frames"], 1)
            self.assertEqual(d["patches"], 1)
            self.assertEqual(d["search_bytes"], 4)
            self.assertEqual(d["replace_bytes"], 4)
            self.assertEqual(d["plain_bytes"], 12)


if __name__ == "__main__":
    unittest.main()
