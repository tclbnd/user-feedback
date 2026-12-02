"""Unit tests for otelgenai."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from otelgenai import analyze_trace_case

ROOT = Path(__file__).resolve().parents[1]


class TestOtelGenAi(unittest.TestCase):
    def test_basic_agent_trace_and_cost(self):
        payload = json.loads((ROOT / "fixtures" / "basic_agent.json").read_text(encoding="utf-8"))
        res = analyze_trace_case(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["root_span_id"], "00f067aa0ba902b7")
        self.assertEqual(res["totals"]["total_cost_micro_usd"], 63000)
        self.assertEqual(res["totals"]["failed_span_count"], 0)

    def test_cli_outputs_json_array(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "genai_trace.py"), "fixtures/basic_agent.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"])
        self.assertEqual(data[0]["name"], "basic_agent")


if __name__ == "__main__":
    unittest.main()
