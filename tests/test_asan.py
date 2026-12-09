import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./ringwal_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_trunc_and_concurrent_clean(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            ops = Path(td) / "a.ops"
            ops.write_text(
                "PUT k1 v1\nBEGIN\nPUT k2 v2\nCOMMIT\nCRASH_TRUNC_ACTIVE 5\nCONCURRENT_TEST 4 4 120\nCHECKPOINT\nRECLAIM\nSTATS\n",
                encoding="utf-8",
            )
            r = subprocess.run([str(BIN), "script", str(db), str(ops)], capture_output=True, text=True, check=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            lines = [json.loads(x) for x in r.stdout.strip().splitlines()]
            ct = [l for l in lines if l["op"] == "concurrent_test"][0]
            self.assertTrue(ct["ok"])


if __name__ == "__main__":
    unittest.main()
