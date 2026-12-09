import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestAsan(unittest.TestCase):
    def test_asan_basic_parse(self):
        sse = 'data: {"ch":0,"delta":"hi <think>ok</think>"}\n\n'
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.sse"
            p.write_text(sse, encoding="utf-8")
            r = subprocess.run([str(ROOT / "ssejson_asan"), "parse", str(p), "4096"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("Sanitizer", r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])


if __name__ == "__main__":
    unittest.main()
