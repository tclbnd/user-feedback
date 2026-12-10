import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SequenceTest(unittest.TestCase):
    def test_single_leader_applies_two_commands(self):
        result = subprocess.run(
            [str(ROOT / "paxoslog"), "run", "examples/sequence.txt"],
            cwd=ROOT, text=True, capture_output=True, timeout=10, check=True,
        )
        self.assertEqual(result.stderr, "")
        first, second, read, state = map(json.loads, result.stdout.splitlines())
        self.assertEqual((first["status"], second["status"]), ("queued", "queued"))
        self.assertEqual((read["tag"], read["status"], read["value"]), ("total", "ok", 42))
        self.assertEqual((state["node"], state["applied"], state["writes"]), (1, 2, 2))
        self.assertEqual(state["values"][2], 42)
