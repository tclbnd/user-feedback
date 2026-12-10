import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./pagedkv").resolve()


def run_scenario(text):
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "scenario.txt"
        path.write_text(text, encoding="utf-8")
        proc = subprocess.run([str(BIN), "run", str(path)], capture_output=True, text=True, timeout=60)
        return proc, [json.loads(line) for line in proc.stdout.strip().splitlines()]


class TestBasic(unittest.TestCase):
    def test_single_short_request_sequential(self):
        proc, lines = run_scenario(
            "INIT 32 8 8\n"
            "SUBMIT 1 1 6 11 12 13 14 15 16 17 18 19 20\n"
            "RUN_ALL 256\n"
            "INSPECT 1\n"
            "POOL_STATS\n"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        submit = lines[0]
        self.assertTrue(submit["ok"])
        self.assertEqual(submit["needed_blocks"], 2)
        inspect = [l for l in lines if l.get("op") == "inspect"][0]
        self.assertEqual(inspect["state"], "DONE")
        self.assertEqual(inspect["prompt_len"], 10)
        self.assertEqual(len(inspect["generated"]), 6)
        self.assertLessEqual(inspect["max_abs_err"], 1e-12)
        pool = [l for l in lines if l.get("op") == "pool_stats"][0]
        self.assertEqual(pool["held_refs"], 0)
        self.assertEqual(pool["leaked_blocks"], 0)
        summary = lines[-1]
        self.assertEqual(summary["op"], "summary")
        self.assertEqual(summary["total_tokens"], 16)
        self.assertEqual(summary["leaked_blocks"], 0)
        self.assertEqual(summary["stalled"] if "stalled" in summary else 0, 0)

    def test_two_sequential_requests_independent(self):
        proc, lines = run_scenario(
            "INIT 32 8 8\n"
            "SUBMIT 1 1 4 21 22 23 24 25 26\n"
            "RUN_ALL 256\n"
            "SUBMIT 2 1 4 31 32 33 34 35 36\n"
            "RUN_ALL 256\n"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reqs = {r["req"]: r for r in lines[-1]["requests"]}
        self.assertEqual(reqs[1]["state"], "DONE")
        self.assertEqual(reqs[2]["state"], "DONE")
        self.assertNotEqual(reqs[1]["out_digest"], reqs[2]["out_digest"])
        self.assertEqual(lines[-1]["leaked_blocks"], 0)


if __name__ == "__main__":
    unittest.main()
