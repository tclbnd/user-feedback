from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasicGradscale(unittest.TestCase):
    def test_even_world_no_overflow_basic_simulate(self) -> None:
        cfg = {
            "world_size": 2,
            "param_size": 8,
            "steps": 3,
            "accum_steps": 1,
            "lr": 0.1,
            "init_scale": 4.0,
            "growth_factor": 2.0,
            "backoff_factor": 0.5,
            "growth_interval": 10,
            "min_scale": 1.0,
            "max_scale": 64.0,
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            r = subprocess.run(
                [sys.executable, "-m", "gradscale", "simulate", str(p)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            j = json.loads(r.stdout.strip())
            self.assertTrue(j["ok"])
            self.assertEqual(j["applied_steps"], 3)
            self.assertEqual(j["skipped_steps"], 0)
            self.assertTrue(j["all_ranks_synced"])

    def test_invalid_command(self) -> None:
        r = subprocess.run(
            [sys.executable, "-m", "gradscale", "badcmd"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout.strip()), {"ok": False, "error": "INVALID"})


if __name__ == "__main__":
    unittest.main()
