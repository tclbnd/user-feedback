"""Contract, regression and property tests for the WAND/Block-Max WAND engine."""

import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

from wandindex.engine import InputError, Index, run

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "wandindex_check.py"
FIXTURES = ROOT / "fixtures"

D = Decimal
SIX = D("0.000001")


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"),
                      parse_float=Decimal, parse_constant=Decimal)


def fmt6(value):
    return format(value.quantize(SIX, rounding=ROUND_HALF_EVEN), "f")


class StrictLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run(load_fixture("strict_wandindex.json"))
        cls.results = cls.report["results"]

    def test_batch_succeeds(self):
        self.assertIsNone(self.report["error"])
        self.assertEqual(len(self.results), 25)

    def test_first_wand_query_ranking_and_counters(self):
        item = self.results[16]
        self.assertEqual(item["op"], "query")
        self.assertEqual(item["hits"], [
            {"doc_id": 1, "score": "12.000000"},
            {"doc_id": 2, "score": "12.000000"},
        ])
        # Only docs 1, 2 and the three-way-tie doc 15 are fully scored;
        # the six low-weight b blocks are skipped by Block-Max pruning.
        self.assertEqual(item["scored_docs"], 3)
        self.assertEqual(item["blocks_skipped"], 6)

    def test_bounds_before_update(self):
        item = self.results[17]
        self.assertIsNone(item["error"])
        self.assertEqual(item["term_max_score"], "7.000000")
        self.assertEqual(item["blocks"][0],
                         {"first_doc": 1, "last_doc": 2, "block_max_score": "7.000000"})
        self.assertEqual(item["blocks"][-1],
                         {"first_doc": 15, "last_doc": 15, "block_max_score": "5.000000"})
        self.assertEqual(len(item["blocks"]), 8)

    def test_replace_and_delete(self):
        self.assertIsNone(self.results[18]["error"])
        self.assertEqual(self.results[19]["op"], "delete")
        self.assertIs(self.results[19]["deleted"], True)
        self.assertIsNone(self.results[19]["error"])

    def test_bounds_reflect_updates(self):
        item = self.results[20]
        self.assertEqual(item["term_max_score"], "5.000000")
        self.assertEqual([b["first_doc"] for b in item["blocks"]],
                         [3, 5, 7, 9, 11, 13, 15])
        self.assertEqual(item["blocks"][-1],
                         {"first_doc": 15, "last_doc": 15, "block_max_score": "5.000000"})

    def test_query_after_updates_and_delete(self):
        item = self.results[21]
        self.assertEqual(item["hits"], [
            {"doc_id": 15, "score": "12.000000"},
            {"doc_id": 16, "score": "8.000000"},
        ])
        self.assertEqual(item["scored_docs"], 15)
        self.assertEqual(item["blocks_skipped"], 0)

    def test_unknown_term_is_empty(self):
        item = self.results[22]
        self.assertEqual(item["hits"], [])
        self.assertEqual(item["scored_docs"], 0)
        self.assertEqual(item["blocks_skipped"], 0)

    def test_negative_weight_rejected_and_state_kept(self):
        bad = self.results[23]
        self.assertEqual(bad["error"], "INVALID_WEIGHT")
        last = self.results[24]
        self.assertEqual(last["hits"], [{"doc_id": 16, "score": "8.000000"}])
        self.assertEqual(last["scored_docs"], 15)


class ErrorCodeTests(unittest.TestCase):
    def run_ops(self, operations, block_size=2):
        return run({"block_size": block_size, "operations": operations})["results"]

    def test_batch_level_errors(self):
        with self.assertRaises(InputError) as ctx:
            run({})
        self.assertEqual(str(ctx.exception), "INVALID_FIXTURE")
        with self.assertRaises(InputError) as ctx:
            run({"operations": "not-a-list"})
        self.assertEqual(str(ctx.exception), "INVALID_FIXTURE")
        with self.assertRaises(InputError) as ctx:
            run([1, 2])
        self.assertEqual(str(ctx.exception), "INVALID_FIXTURE")
        with self.assertRaises(InputError) as ctx:
            run({"operations": []})
        self.assertEqual(str(ctx.exception), "INVALID_BLOCK_SIZE")
        with self.assertRaises(InputError) as ctx:
            run({"block_size": 0, "operations": []})
        self.assertEqual(str(ctx.exception), "INVALID_BLOCK_SIZE")
        with self.assertRaises(InputError) as ctx:
            run({"block_size": "2", "operations": []})
        self.assertEqual(str(ctx.exception), "INVALID_BLOCK_SIZE")

    def test_operation_and_doc_id_codes(self):
        results = self.run_ops([
            "not-a-dict",
            {"op": "frobnicate"},
            {"op": "upsert", "doc_id": -1, "weights": {"a": 1}},
            {"op": "upsert", "doc_id": "1", "weights": {"a": 1}},
            {"op": "upsert", "doc_id": True, "weights": {"a": 1}},
            {"op": "delete", "doc_id": -3},
            {"op": "query", "weights": {"a": 1}, "top_k": 0},
            {"op": "query", "weights": {"a": 1}, "top_k": 2.0},
            {"op": "query", "weights": {"a": 1}, "top_k": "2"},
            {"op": "bounds"},
            {"op": "bounds", "term": 7},
        ])
        codes = [r["error"] for r in results]
        self.assertEqual(codes, [
            "INVALID_OPERATION", "INVALID_OPERATION",
            "INVALID_DOC_ID", "INVALID_DOC_ID", "INVALID_DOC_ID",
            "INVALID_DOC_ID",
            "INVALID_TOP_K", "INVALID_TOP_K", "INVALID_TOP_K",
            "INVALID_TERM", "INVALID_TERM",
        ])
        self.assertEqual(results[0]["op"], None)

    def test_weight_codes(self):
        results = self.run_ops([
            {"op": "upsert", "doc_id": 1, "weights": []},
            {"op": "upsert", "doc_id": 1, "weights": {"a": -0.5}},
            {"op": "upsert", "doc_id": 1, "weights": {"a": "1"}},
            {"op": "upsert", "doc_id": 1, "weights": {"a": None}},
            {"op": "upsert", "doc_id": 1, "weights": {"a": True}},
            {"op": "upsert", "doc_id": 1, "weights": {"a": float("nan")}},
            {"op": "query", "weights": [], "top_k": 1},
            {"op": "query", "weights": {"a": -2}, "top_k": 1},
        ])
        self.assertEqual([r["error"] for r in results], [
            "INVALID_WEIGHTS", "INVALID_WEIGHT", "INVALID_WEIGHT",
            "INVALID_WEIGHT", "INVALID_WEIGHT", "INVALID_WEIGHT",
            "INVALID_WEIGHTS", "INVALID_WEIGHT",
        ])

    def test_metadata_and_filter_codes(self):
        results = self.run_ops([
            {"op": "upsert", "doc_id": 1, "weights": {"a": 1}, "metadata": []},
            {"op": "upsert", "doc_id": 1, "weights": {"a": 1}, "metadata": {"k": [1]}},
            {"op": "query", "weights": {"a": 1}, "top_k": 1, "filter": []},
            {"op": "query", "weights": {"a": 1}, "top_k": 1, "filter": {"k": {"x": 1}}},
        ])
        self.assertEqual([r["error"] for r in results], [
            "INVALID_METADATA", "INVALID_METADATA",
            "INVALID_FILTER", "INVALID_FILTER",
        ])

    def test_invalid_operation_does_not_abort_batch(self):
        report = run({"block_size": 2, "operations": [
            {"op": "query", "weights": {"a": 1}, "top_k": 1},
            {"op": "bogus"},
            {"op": "upsert", "doc_id": 0, "weights": {"a": 1}},
        ]})
        self.assertIsNone(report["error"])
        self.assertEqual([r["error"] for r in report["results"]],
                         [None, "INVALID_OPERATION", None])


class RankingSemanticsTests(unittest.TestCase):
    def test_tie_break_by_doc_id_and_zero_scores_kept(self):
        report = run({"block_size": 2, "operations": [
            {"op": "upsert", "doc_id": 5, "weights": {"a": 1}},
            {"op": "upsert", "doc_id": 2, "weights": {"a": 1}},
            {"op": "upsert", "doc_id": 9, "weights": {"a": 0}},
            {"op": "query", "weights": {"a": 0}, "top_k": 3},
        ]})
        hits = report["results"][3]["hits"]
        # Every a-posting candidate scores zero; id ascending decides.
        self.assertEqual(hits, [
            {"doc_id": 2, "score": "0.000000"},
            {"doc_id": 5, "score": "0.000000"},
            {"doc_id": 9, "score": "0.000000"},
        ])

    def test_filter_requires_presence_and_bool_is_not_number(self):
        report = run({"block_size": 2, "operations": [
            {"op": "upsert", "doc_id": 1, "weights": {"a": 1}, "metadata": {"flag": True}},
            {"op": "upsert", "doc_id": 2, "weights": {"a": 1}, "metadata": {"flag": 1}},
            {"op": "upsert", "doc_id": 3, "weights": {"a": 1}, "metadata": {}},
            {"op": "query", "weights": {"a": 1}, "top_k": 10, "filter": {"flag": 1}},
            {"op": "query", "weights": {"a": 1}, "top_k": 10, "filter": {"flag": True}},
            {"op": "query", "weights": {"a": 1}, "top_k": 10, "filter": {"missing": None}},
        ]})
        r = report["results"]
        self.assertEqual([h["doc_id"] for h in r[3]["hits"]], [2])
        self.assertEqual([h["doc_id"] for h in r[4]["hits"]], [1])
        self.assertEqual(r[5]["hits"], [])

    def test_decimal_half_even_six_places(self):
        # 0.1234565 -> six decimals, half even keeps 6 (the 6th digit is even).
        index = Index(4)
        index.upsert(1, {"a": D("0.1234565")}, {})
        out = index.search({"a": D("1")}, 1, {})
        self.assertEqual(out["hits"][0]["score"], "0.123456")
        # 0.1234575 -> the 6th digit 7 rounds up to 8.
        index.upsert(2, {"a": D("0.1234575")}, {})
        out = index.search({"a": D("1")}, 2, {})
        self.assertEqual([h["score"] for h in out["hits"]],
                         ["0.123458", "0.123456"])

    def test_bounds_preserve_precision_and_min_six_decimals(self):
        index = Index(1)
        index.upsert(1, {"a": D("0.123456789")}, {})
        index.upsert(2, {"a": D("7")}, {})
        bounds = index.bounds("a")
        self.assertEqual(bounds["term_max_score"], "7.000000")
        scores = {b["first_doc"]: b["block_max_score"] for b in bounds["blocks"]}
        self.assertEqual(scores[1], "0.123456789")
        self.assertEqual(scores[2], "7.000000")
        self.assertEqual(index.bounds("ghost")["term_max_score"], "0.000000")
        self.assertEqual(index.bounds("ghost")["blocks"], [])

    def test_delete_missing_is_successful_noop(self):
        index = Index(2)
        self.assertIs(index.delete(42), False)
        out = index.search({"a": D(1)}, 1, {})
        self.assertEqual(out["hits"], [])

    def test_repeated_upsert_replaces_vector_and_bounds(self):
        index = Index(2)
        index.upsert(1, {"a": D(9), "b": D(9)}, {})
        index.upsert(1, {"a": D(1)}, {})
        bounds_a = index.bounds("a")
        bounds_b = index.bounds("b")
        self.assertEqual(bounds_a["term_max_score"], "1.000000")
        self.assertEqual(bounds_b["term_max_score"], "0.000000")
        out = index.search({"a": D(1), "b": D(1)}, 1, {})
        self.assertEqual(out["hits"], [{"doc_id": 1, "score": "1.000000"}])


class PropertyFuzzTests(unittest.TestCase):
    """Random dynamic sequences must match an independent exhaustive oracle."""

    def test_random_sequences_match_oracle(self):
        rng = random.Random(20261207)
        for seed in range(24):
            bs = rng.choice([1, 2, 3, 4])
            terms = ["a", "b", "c"]
            fixture = {"block_size": bs, "operations": []}
            docs = {}
            expected_hits = []
            for _ in range(60):
                choice = rng.random()
                if choice < 0.6 or not docs:
                    doc = rng.randint(0, 14)
                    weights = {t: D(rng.choice([0, 1, 2, 3, 0.5]))
                               for t in terms if rng.random() < 0.5}
                    meta = {"region": rng.choice(["east", "west"])} if rng.random() < 0.6 else {}
                    fixture["operations"].append(
                        {"op": "upsert", "doc_id": doc, "weights": weights, "metadata": meta})
                    docs[doc] = (weights, meta)
                elif choice < 0.75:
                    doc = rng.choice(list(docs))
                    fixture["operations"].append({"op": "delete", "doc_id": doc})
                    docs.pop(doc, None)
                else:
                    k = rng.randint(1, 4)
                    q = {t: D(rng.choice([0, 1, 2])) for t in terms if rng.random() < 0.8} or {"a": D(1)}
                    req = {"region": rng.choice(["east", "west"])} if rng.random() < 0.5 else {}
                    fixture["operations"].append(
                        {"op": "query", "weights": q, "top_k": k, "filter": req})
                    candidates = set()
                    for t in q:
                        candidates.update(d for d, (wv, _m) in docs.items() if t in wv)
                    rows = []
                    for d in candidates:
                        wv, meta = docs[d]
                        if any(k not in meta or meta[k] != v for k, v in req.items()):
                            continue
                        score = sum((qw * wv.get(t, D(0)) for t, qw in q.items()), D(0))
                        rows.append((score, d))
                    rows.sort(key=lambda sd: (-sd[0], sd[1]))
                    expected_hits.append([
                        {"doc_id": d, "score": fmt6(s)} for s, d in rows[:k]])
            report = run(fixture)
            self.assertIsNone(report["error"])
            queries = [r for r in report["results"] if r["op"] == "query"]
            self.assertEqual([q["hits"] for q in queries], expected_hits,
                             msg="seed %d" % seed)
            for q in queries:
                self.assertGreaterEqual(q["scored_docs"], 0)
                self.assertGreaterEqual(q["blocks_skipped"], 0)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(CHECK), *args],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60)

    def test_cli_fixture_and_json_flag(self):
        proc = self.run_cli(str(FIXTURES / "basic_wandindex.json"), "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertIsNone(report["error"])
        self.assertEqual(report["results"][3]["hits"][0]["doc_id"], 7)

    def test_cli_missing_file_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.json"
            proc = self.run_cli(str(missing))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout)["error"], "INVALID_FIXTURE")

    def test_cli_bad_block_size_exit_1(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            fh.write(json.dumps({"block_size": 0, "operations": []}))
            path = fh.name
        try:
            proc = self.run_cli(path)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stdout)["error"], "INVALID_BLOCK_SIZE")
        finally:
            os.unlink(path)

    def test_cli_invalid_json_exit_1(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            fh.write("{not json")
            path = fh.name
        try:
            proc = self.run_cli(path)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stdout)["error"], "INVALID_FIXTURE")
        finally:
            os.unlink(path)

    def test_cli_missing_argument_exit_2(self):
        proc = subprocess.run([sys.executable, str(CHECK)], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
