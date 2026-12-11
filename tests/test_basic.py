from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasicQCache(unittest.TestCase):
    def test_basic_put_get_del(self) -> None:
        script = "\n".join([
            "INIT 512 1000 200",
            "PUT a v1 1 t1",
            "PUT b v2 1 t2",
            "GET a",
            "DEL a 2",
            "GET a",
            "GET b",
        ]) + "\n"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.txt"
            p.write_text(script, encoding="utf-8")
            r = subprocess.run([sys.executable, "-m", "qcache", "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
            self.assertEqual(outs[0], {"op": "get", "key": "a", "status": "hit", "value": "v1", "ver": 1})
            self.assertEqual(outs[1], {"op": "get", "key": "a", "status": "miss", "value": "", "ver": 0})
            self.assertEqual(outs[2], {"op": "get", "key": "b", "status": "hit", "value": "v2", "ver": 1})

    def test_invalid_cmd(self) -> None:
        r = subprocess.run([sys.executable, "-m", "qcache", "bad"], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout.strip()), {"ok": False, "error": "INVALID"})


if __name__ == "__main__":
    unittest.main()
