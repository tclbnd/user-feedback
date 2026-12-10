import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_case(binary, source):
    with tempfile.TemporaryDirectory() as directory:
        case = Path(directory) / "input.txt"
        case.write_text(source, encoding="utf-8")
        return subprocess.run(
            [str(ROOT / binary), "run", str(case)],
            capture_output=True, text=True, timeout=5,
        )


class SmokeTests(unittest.TestCase):
    def test_straight_line_integer_arithmetic(self):
        result = run_case("wasmvm", """
func add i32 i32 -> i32
local.get 0
local.get 1
i32.add
endfunc
run add 30 2147483647 1
""")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout), {
            "status": "ok", "gas": 4, "pages": 0,
            "values": [["i32", "-2147483648"]], "bytes": [],
        })

    def test_calls_floats_and_typed_storage(self):
        result = run_case("wasmvm", """
memory 1 2
watch 0 7 65536
func main f64 -> f64 i64
i32.const 0
local.get 0
call scale
f64.store 0
i32.const 0
f64.load 0
i64.const -9
endfunc
func scale f64 -> f64
local.get 0
f64.const 2.5
f64.mul
endfunc
run main 30 2
""")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout), {
            "status": "ok", "gas": 12, "pages": 1,
            "values": [["f64", "5"], ["i64", "-9"]], "bytes": [0, 64, None],
        })


if __name__ == "__main__":
    unittest.main()
