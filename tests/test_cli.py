import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ReplayTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-B", "hllsketch_check.py", *args],
                              capture_output=True, text=True, timeout=5)

    def replay(self, fixture):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8", dir=ROOT) as handle:
            json.dump(fixture, handle)
        try:
            result = self.run_cli("--json", handle.name)
        finally:
            os.unlink(handle.name)
        return result.returncode, json.loads(result.stdout)

    def test_empty(self):
        result = self.run_cli("fixtures/empty.json")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["results"][0]["estimate"], 0.0)

    def test_missing_fixture(self):
        result = self.run_cli("--json", "missing.json")
        self.assertEqual((result.returncode, json.loads(result.stdout)),
                         (1, {"error": {"code": "BAD_FIXTURE"}}))

    def test_region_overlap_promotes(self):
        with open(os.path.join(ROOT, "fixtures/region_overlap.json")) as handle:
            fixture = json.load(handle)
        code, report = self.replay(fixture)
        self.assertEqual(code, 0)
        south = report["results"][0]
        self.assertEqual(south["mode"], "dense")
        self.assertEqual(south["promotions"], 1)
        self.assertEqual(report["results"][1].keys(), {"estimate"})
        self.assertGreaterEqual(report["results"][1]["estimate"], 0.0)

    def test_sparse_stays_sparse_below_threshold(self):
        _, report = self.replay({
            "sketches": {"s": {"p": 4, "sparse_threshold": 4}},
            "ops": [{"op": "add", "name": "s", "hashes": ["0" * 16]},
                    {"op": "stats", "name": "s"}]})
        stats = report["results"][0]
        self.assertEqual((stats["mode"], stats["occupied"], stats["promotions"]),
                         ("sparse", 1, 0))

    def test_zero_threshold_promotes_on_first_record(self):
        _, report = self.replay({
            "sketches": {"s": {"p": 4, "sparse_threshold": 0}},
            "ops": [{"op": "add", "name": "s", "items": ["a"]},
                    {"op": "stats", "name": "s"}]})
        stats = report["results"][0]
        self.assertEqual((stats["mode"], stats["promotions"]), ("dense", 1))

    def test_merge_is_union_of_registers(self):
        _, report = self.replay({
            "sketches": {"a": {"p": 4}, "b": {"p": 4}},
            "ops": [{"op": "add", "name": "a", "items": ["x", "y"]},
                    {"op": "add", "name": "b", "items": ["y", "z"]},
                    {"op": "merge", "name": "a", "source": "b"},
                    {"op": "stats", "name": "a"}]})
        self.assertGreaterEqual(report["results"][0]["occupied"], 3)

    def test_intersection_duplicate_names(self):
        _, report = self.replay({
            "sketches": {"a": {"p": 4}, "b": {"p": 4}},
            "ops": [{"op": "add", "name": "a", "items": ["x"]},
                    {"op": "add", "name": "b", "items": ["x", "y"]},
                    {"op": "intersection", "names": ["a", "a", "b"]}]})
        self.assertGreaterEqual(report["results"][0]["estimate"], 0.0)

    def assert_error(self, fixture, code):
        exit_code, report = self.replay(fixture)
        self.assertEqual((exit_code, report), (1, {"error": {"code": code}}))

    def test_invalid_precision(self):
        self.assert_error({"sketches": {"s": {"p": 17}}}, "INVALID_PRECISION")
        self.assert_error({"sketches": {"s": {"p": True}}}, "INVALID_PRECISION")

    def test_invalid_threshold(self):
        self.assert_error({"sketches": {"s": {"p": 4, "sparse_threshold": -1}}},
                          "INVALID_THRESHOLD")
        self.assert_error({"sketches": {"s": {"p": 4, "sparse_threshold": 17}}},
                          "INVALID_THRESHOLD")

    def test_invalid_operation(self):
        self.assert_error({"sketches": {"s": {"p": 4}},
                           "ops": [{"op": "delete", "name": "s"}]},
                          "INVALID_OPERATION")
        self.assert_error({"sketches": {"s": {"p": 4}},
                           "ops": [{"op": "stats"}]}, "INVALID_OPERATION")

    def test_unknown_sketch(self):
        self.assert_error({"ops": [{"op": "stats", "name": "nope"}]},
                          "UNKNOWN_SKETCH")

    def test_invalid_item(self):
        self.assert_error({"sketches": {"s": {"p": 4}},
                           "ops": [{"op": "add", "name": "s", "items": [3]}]},
                          "INVALID_ITEM")

    def test_invalid_hash(self):
        for token in ("xyz", "0" * 15, "0" * 17):
            self.assert_error({"sketches": {"s": {"p": 4}},
                               "ops": [{"op": "add", "name": "s",
                                        "hashes": [token]}]},
                              "INVALID_HASH")

    def test_incompatible_precision(self):
        self.assert_error({"sketches": {"a": {"p": 4}, "b": {"p": 5}},
                           "ops": [{"op": "merge", "name": "a",
                                    "source": "b"}]},
                          "INCOMPATIBLE_PRECISION")
        self.assert_error({"sketches": {"a": {"p": 4}, "b": {"p": 5}},
                           "ops": [{"op": "intersection",
                                    "names": ["a", "b"]}]},
                          "INCOMPATIBLE_PRECISION")

