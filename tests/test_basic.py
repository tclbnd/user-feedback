import json
from pathlib import Path
import subprocess
import tempfile
import unittest


BINARY = Path(__file__).resolve().parents[1] / "egraph"


def run_spec(binary, source, env=None):
    with tempfile.TemporaryDirectory() as folder:
        spec = Path(folder) / "input.txt"
        spec.write_text(source, encoding="utf-8")
        return subprocess.run([str(binary), "run", str(spec)], text=True, capture_output=True,
                              timeout=8, env=env)


class CommandTests(unittest.TestCase):
    def test_literal_rewrite(self):
        result = run_spec(BINARY, "cost add 8\nrule (add 2 3) -> 5\nexpr (add 2 3)\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)["results"][0]
        self.assertEqual((row["expression"], row["cost"]), ("5", 1))
        self.assertTrue(row["equivalent"])

    def test_multiple_inputs(self):
        result = run_spec(BINARY, "expr (and mask 3) # keep\nexpr 0007\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r["expression"] for r in json.loads(result.stdout)["results"]],
                         ["(and mask 3)", "7"])

    def test_missing_parenthesis(self):
        result = run_spec(BINARY, "expr (add a b\n")
        self.assertEqual(result.returncode, 2)
        self.assertIn("line 1", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
