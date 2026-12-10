import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./pagedkv_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_sequential_request_clean(self):
        text = (
            "INIT 16 8 8\n"
            "SUBMIT 1 1 5 41 42 43 44 45 46 47 48 49\n"
            "RUN_ALL 128\n"
            "INSPECT 1\n"
            "POOL_STATS\n"
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "scenario.txt"
            path.write_text(text, encoding="utf-8")
            proc = subprocess.run([str(BIN), "run", str(path)], capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        inspect = [l for l in lines if l.get("op") == "inspect"][0]
        self.assertEqual(inspect["state"], "DONE")
        self.assertEqual(len(inspect["generated"]), 5)
        self.assertEqual(lines[-1]["leaked_blocks"], 0)


if __name__ == "__main__":
    unittest.main()
