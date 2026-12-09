import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasic(unittest.TestCase):
    def test_single_event_basic(self):
        sse = (
            'data: {"ch":0,"delta":"Hello <think>plan</think><tool_call id=\\"t1\\" name=\\"calc\\">{\\"x\\":1}</tool_call> world"}\n\n'
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.sse"
            p.write_text(sse, encoding="utf-8")
            r = subprocess.run([str(ROOT / "ssejson"), "parse", str(p), "4096"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["events"], 1)
            self.assertEqual(d["tool_calls"], 1)
            self.assertEqual(d["think_bytes"], 4)
            self.assertEqual(d["text_bytes"], 12)


if __name__ == "__main__":
    unittest.main()
