import json
import unittest

from test_basic import ROOT, run_case


@unittest.skipUnless((ROOT / "wasmvm_asan").is_file(), "build with make asan")
class SanitizerTests(unittest.TestCase):
    def rows(self, source):
        proc = run_case("wasmvm_asan", source)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_signed_division_extremes(self):
        rows = self.rows("""
func small i32 i32 -> i32
local.get 0
local.get 1
i32.div_s
endfunc
func large i64 i64 -> i64
local.get 0
local.get 1
i64.div_s
endfunc
run small 10 -2147483648 -1
run large 10 -9223372036854775808 -1
run large 10 -9223372036854775808 0
run large 10 -9223372036854775808 2
""")
        self.assertEqual([(row["code"], row["gas"]) for row in rows[:3]],
                         [("div_overflow", 3), ("div_overflow", 3), ("div_zero", 3)])
        self.assertEqual(rows[3]["values"], [["i64", "-4611686018427387904"]])

    def test_nested_trap_restores_installed_pages(self):
        rows = self.rows("""
memory 1 3
watch 0 65536
func root - -> -
call touch
unreachable
endfunc
func touch - -> -
i32.const 0
i32.const 99
i32.store 0
i32.const 2
memory.grow
drop
i32.const 65536
i32.const 22
i32.store 0
endfunc
run root 30
run touch 30
""")
        self.assertEqual(rows, [
            {"status": "trap", "code": "unreachable", "gas": 12, "pages": 1,
             "values": [], "bytes": [0, None]},
            {"status": "ok", "gas": 10, "pages": 3, "values": [], "bytes": [99, 22]},
        ])


if __name__ == "__main__":
    unittest.main()
