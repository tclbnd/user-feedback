import json
import subprocess
import sys
import unittest
from pathlib import Path

from cuckoofilter import (CuckooFilter, ErrorCode, FilterError, evaluate)


ROOT = Path(__file__).resolve().parent.parent


class CacheTests(unittest.TestCase):
    def test_insert_and_lookup(self):
        table = CuckooFilter()
        self.assertTrue(table.insert("page:green"))
        self.assertTrue(table.lookup("page:green"))

    def test_delete_missing(self):
        self.assertFalse(CuckooFilter().delete("page:absent"))

    def test_no_key_storage(self):
        table = CuckooFilter()
        table.insert("page:green")
        self.assertFalse(any("page:green" in str(v) for v in vars(table).values()))

    def test_duplicates_and_incremental_delete(self):
        table = CuckooFilter(num_buckets=4, bucket_size=4)
        for _ in range(3):
            self.assertTrue(table.insert("page:dup"))
        self.assertEqual(table.snapshot()["count"], 3)
        self.assertTrue(table.delete("page:dup"))
        self.assertTrue(table.lookup("page:dup"))
        self.assertEqual(table.snapshot()["count"], 2)
        self.assertTrue(table.delete("page:dup"))
        self.assertEqual(table.snapshot()["count"], 1)
        self.assertTrue(table.delete("page:dup"))
        self.assertFalse(table.lookup("page:dup"))
        self.assertFalse(table.delete("page:dup"))

    def test_failed_insert_preserves_state(self):
        table = CuckooFilter(num_buckets=4, bucket_size=1, fp_bits=12,
                             max_kicks=2, seed=2)
        for key in ("k20", "k50", "k4"):
            table.insert(key)
        before = table.snapshot()
        self.assertIs(table.insert("k4"), ErrorCode.FILTER_FULL)
        self.assertEqual(table.snapshot(), before)
        self.assertTrue(table.lookup("k20"))
        self.assertTrue(table.lookup("k50"))

    def test_kick_relocation_is_deterministic(self):
        def run():
            table = CuckooFilter(num_buckets=4, bucket_size=1, fp_bits=12,
                                 max_kicks=2, seed=2)
            return evaluate({"config": {"num_buckets": 4, "bucket_size": 1,
                                        "fp_bits": 12, "max_kicks": 2, "seed": 2},
                             "ops": [["insert", "k20"], ["insert", "k50"],
                                     ["insert", "k4"], ["snapshot"]]})
        first = run()
        self.assertEqual(first["total_kicks"], 2)
        self.assertEqual(first, run())

    def test_fixture_replay(self):
        fixture = json.loads((ROOT / "fixtures" / "strict_cuckoofilter.json")
                             .read_text(encoding="utf-8"))
        expected = evaluate(fixture)
        self.assertEqual(expected["total_kicks"], 2)
        self.assertEqual(expected["results"][5], {"error": "FILTER_FULL"})
        self.assertEqual(expected["results"][6], expected["results"][4])

    def test_invalid_configs(self):
        for config, code in [
            ({"num_buckets": 3}, ErrorCode.INVALID_BUCKETS),
            ({"bucket_size": 0}, ErrorCode.INVALID_BUCKET_SIZE),
            ({"fp_bits": 0}, ErrorCode.INVALID_FP_BITS),
            ({"fp_bits": 17}, ErrorCode.INVALID_FP_BITS),
            ({"max_kicks": -1}, ErrorCode.INVALID_MAX_KICKS),
            ({"seed": -1}, ErrorCode.INVALID_SEED),
            ({"seed": 1 << 32}, ErrorCode.INVALID_SEED),
        ]:
            with self.assertRaises(FilterError) as ctx:
                CuckooFilter(**config)
            self.assertEqual(ctx.exception.code, code)

    def test_invalid_operations(self):
        for ops, code in [
            ([["bogus", "x"]], ErrorCode.INVALID_OPERATION),
            ([["insert"]], ErrorCode.INVALID_OPERATION),
            ([["snapshot", 1]], ErrorCode.INVALID_OPERATION),
            ([["insert", 5]], ErrorCode.INVALID_KEY),
        ]:
            with self.assertRaises(FilterError) as ctx:
                evaluate({"ops": ops})
            self.assertEqual(ctx.exception.code, code)

    def test_cli_reports_errors_and_results(self):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "cuckoofilter_check.py"),
             str(ROOT / "fixtures" / "strict_cuckoofilter.json")],
            capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["total_kicks"], 2)


if __name__ == "__main__":
    unittest.main()
