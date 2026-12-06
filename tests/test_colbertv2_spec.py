"""Spec-level regression tests for the ColBERTv2/PLAID CLI (stdlib only)."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-B", "colbertv2_check.py"]


def run_cli(payload=None, raw_text=None, extra_args=(), cwd=ROOT):
    """Run the CLI against a temporary fixture.

    Returns (returncode, stdout_json_or_None, stderr_text).
    """
    with tempfile.TemporaryDirectory(dir=str(ROOT)) as tmp:
        path = Path(tmp) / "fixture.json"
        if raw_text is not None:
            path.write_text(raw_text, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")
        proc = subprocess.run(
            [*CLI, str(path), *extra_args],
            cwd=cwd,
            capture_output=True,
            text=True,
        )
    try:
        report = json.loads(proc.stdout)
    except (json.JSONDecodeError, ValueError):
        report = None
    return proc.returncode, report, proc.stderr


BASE = {
    "centroids": [[1, 0], [0, 1]],
    "nbits": 1,
    "bucket_weights": [0, 0],
    "documents": [
        {"doc_id": "a", "doc_tokens": [[3, 0]]},
        {"doc_id": "b", "doc_tokens": [[0, 4]]},
    ],
    "query": {"q_tokens": [[20, 0]], "nprobe": 1, "k": 10},
}


class HappyPathTests(unittest.TestCase):
    def test_basic_fixture_full_contract(self):
        payload = json.loads(
            Path(ROOT, "fixtures/basic_colbertv2.json").read_text(encoding="utf-8")
        )
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 1)
        self.assertEqual(report["probed_centroids"], [[0]])
        self.assertEqual(report["results"], [{"doc_id": "aisle", "score": 1.0}])
        docs = {d["doc_id"]: d for d in report["index"]["documents"]}
        self.assertEqual(docs["aisle"]["tokens"], [{"centroid": 0, "residual": "c0"}])
        self.assertEqual(docs["yon"]["tokens"], [{"centroid": 1, "residual": "c0"}])
        self.assertEqual(docs["aisle"]["reconstruction_rmse"], 0.0)
        self.assertEqual(report["index"]["postings"], [["aisle"], ["yon"]])
        self.assertEqual(report["index"]["bucket_cutoffs"], [0.0])

    def test_strict_fixture_contract(self):
        payload = json.loads(
            Path(ROOT, "fixtures/strict_colbertv2.json").read_text(encoding="utf-8")
        )
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 2)  # public only, before ndocs
        self.assertEqual(report["probed_centroids"], [[0], [1]])
        by_id = {d["doc_id"]: d for d in report["index"]["documents"]}
        self.assertEqual(
            by_id["atlas"]["tokens"],
            [{"centroid": 0, "residual": "70"}, {"centroid": 1, "residual": "a0"}],
        )
        self.assertEqual(
            by_id["index"]["tokens"],
            [{"centroid": 1, "residual": "d0"}, {"centroid": 2, "residual": "a0"}],
        )
        self.assertEqual(by_id["atlas"]["reconstruction_rmse"], 0.06639)
        self.assertEqual(by_id["index"]["reconstruction_rmse"], 0.088409)
        self.assertEqual(by_id["blank"]["tokens"], [])
        self.assertEqual(by_id["blank"]["reconstruction_rmse"], 0.0)
        self.assertEqual(
            report["results"],
            [
                {"doc_id": "atlas", "score": 2.129736},
                {"doc_id": "index", "score": 1.56185},
            ],
        )

    def test_randomized_wide_fixture_all_features(self):
        import random

        sys.path.insert(0, str(ROOT))
        try:
            import colbertv2_check as cb
        finally:
            sys.path.remove(str(ROOT))

        rng = random.Random(20261207)
        d_dim, c_count, nbits = 8, 5, 2
        centroids = [[rng.uniform(-1, 1) for _ in range(d_dim)] for _ in range(c_count)]
        cutoffs = [-0.6, 0.0, 0.6]
        weights = [-0.9, -0.3, 0.3, 0.9]
        documents = []
        for i in range(24):
            tokens = [
                [rng.uniform(-2, 2) for _ in range(d_dim)]
                for _ in range(rng.randint(1, 4))
            ]
            documents.append(
                {
                    "doc_id": f"doc-{i:02d}",
                    "doc_tokens": tokens,
                    "meta": {"shelf": rng.choice(["a", "b"]), "n": i},
                }
            )
        payload = {
            "centroids": centroids,
            "nbits": nbits,
            "bucket_cutoffs": cutoffs,
            "bucket_weights": weights,
            "documents": documents,
            "query": {
                "q_tokens": [[rng.uniform(-1, 1) for _ in range(d_dim)] for _ in range(3)],
                "q_weights": [1.0, 0.5, 2.0],
                "nprobe": 2,
                "k": 7,
                "ndocs": 6,
                "filter": {"shelf": "a"},
            },
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        # Hex width: ceil(D*nbits/8) bytes -> twice as many hex chars.
        expected_hex_len = ((d_dim * nbits + 7) // 8) * 2
        for doc in report["index"]["documents"]:
            self.assertIn("reconstruction_rmse", doc)
            self.assertGreaterEqual(doc["reconstruction_rmse"], 0.0)
            for token in doc["tokens"]:
                self.assertEqual(len(token["residual"]), expected_hex_len)
                codes = cb.decode_residual(token["residual"], nbits, d_dim)
                self.assertEqual(len(codes), d_dim)
                self.assertTrue(all(0 <= code < (1 << nbits) for code in codes))
                self.assertIn(token["centroid"], range(c_count))
        # Probing shape: one list of nprobe ids per query token.
        self.assertEqual(len(report["probed_centroids"]), 3)
        self.assertTrue(all(len(cells) == 2 for cells in report["probed_centroids"]))
        # Candidate count is post-filter/pre-quota; results respect k/ndocs.
        self.assertLessEqual(report["candidate_docs"], len(documents))
        self.assertLessEqual(len(report["results"]), min(payload["query"]["k"], payload["query"]["ndocs"]))
        scores = [row["score"] for row in report["results"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        meta_by_id = {d["doc_id"]: d["meta"] for d in documents}
        for row in report["results"]:
            self.assertEqual(meta_by_id[row["doc_id"]]["shelf"], "a")

    def test_repeated_runs_are_deterministic(self):
        payload = json.loads(
            Path(ROOT, "fixtures/strict_colbertv2.json").read_text(encoding="utf-8")
        )
        rc1, r1, err1 = run_cli(payload)
        rc2, r2, err2 = run_cli(payload)
        self.assertEqual(rc1, 0, err1)
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True))

    def test_json_flag_accepted(self):
        rc, report, err = run_cli(BASE, extra_args=("--json",))
        self.assertEqual(rc, 0, err)
        self.assertIn("results", report)

    def test_ndocs_prunes_rerank_pool(self):
        # Four docs all share centroid 0; centroid stage order is a/b/c/d by
        # id tie; ndocs=2 must send only the first two to residual rerank and
        # candidate_docs must still count all four filtered matches.
        payload = {
            "centroids": [[1, 0]],
            "nbits": 1,
            "bucket_cutoffs": [0.0],
            "bucket_weights": [0.0, 0.0],
            "documents": [
                {"doc_id": "d3", "doc_tokens": [[1, 0]]},
                {"doc_id": "d1", "doc_tokens": [[1, 0]]},
                {"doc_id": "d2", "doc_tokens": [[1, 0]]},
                {"doc_id": "d0", "doc_tokens": [[1, 0]]},
            ],
            "query": {"q_tokens": [[1, 0]], "nprobe": 1, "ndocs": 2, "k": 10},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 4)
        self.assertEqual([r["doc_id"] for r in report["results"]], ["d0", "d1"])

    def test_ndocs_zero_returns_empty(self):
        payload = dict(BASE)
        payload["query"] = dict(BASE["query"], ndocs=0)
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 1)
        self.assertEqual(report["results"], [])

    def test_k_zero_returns_empty(self):
        payload = dict(BASE)
        payload["query"] = dict(BASE["query"], k=0)
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["results"], [])

    def test_metadata_filter_exact_match_and_missing_key(self):
        payload = {
            "centroids": [[1, 0]],
            "nbits": 1,
            "bucket_cutoffs": [0.0],
            "bucket_weights": [0.0, 0.0],
            "documents": [
                {"doc_id": "a", "doc_tokens": [[1, 0]], "meta": {"shelf": "x"}},
                {"doc_id": "b", "doc_tokens": [[1, 0]], "meta": {"shelf": "y"}},
                {"doc_id": "c", "doc_tokens": [[1, 0]]},
                {"doc_id": "d", "doc_tokens": [[1, 0]], "meta": {"shelf": None}},
            ],
            "query": {"q_tokens": [[1, 0]], "filter": {"shelf": "x"}},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 1)
        self.assertEqual([r["doc_id"] for r in report["results"]], ["a"])

        payload["query"]["filter"] = {"shelf": None}
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 1)
        self.assertEqual(report["results"][0]["doc_id"], "d")

    def test_query_weights_change_ranking(self):
        # Two tokens; doc a matches token 0 strongly, doc b matches token 1.
        payload = {
            "centroids": [[1, 0], [0, 1]],
            "nbits": 1,
            "bucket_cutoffs": [0.0],
            "bucket_weights": [0.0, 0.0],
            "documents": [
                {"doc_id": "a", "doc_tokens": [[1, 0]]},
                {"doc_id": "b", "doc_tokens": [[0, 1]]},
            ],
            "query": {"q_tokens": [[1, 0], [0, 1]], "q_weights": [1, 1]},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual([r["doc_id"] for r in report["results"]], ["a", "b"])
        payload["query"]["q_weights"] = [0.0, 10.0]
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual([r["doc_id"] for r in report["results"]], ["b", "a"])

    def test_residual_rerank_reorders_tied_centroid_candidates(self):
        # Single centroid [1,0] makes stage-1 centroid scores identical; the
        # decoded residuals must decide the final order (b beats a although
        # doc id "a" sorts first).
        payload = {
            "centroids": [[1, 0]],
            "nbits": 1,
            "bucket_cutoffs": [0.0],
            "bucket_weights": [-0.5, 0.5],
            "documents": [
                {"doc_id": "a", "doc_tokens": [[1, 1]]},
                {"doc_id": "b", "doc_tokens": [[1, 0]]},
            ],
            "query": {"q_tokens": [[1, 0]], "nprobe": 1},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 2)
        by_id = {d["doc_id"]: d for d in report["index"]["documents"]}
        self.assertEqual(by_id["a"]["tokens"][0]["residual"], "40")
        self.assertEqual(by_id["b"]["tokens"][0]["residual"], "c0")
        self.assertEqual([r["doc_id"] for r in report["results"]], ["b", "a"])
        self.assertGreater(report["results"][0]["score"], report["results"][1]["score"])

        # ndocs=1 keeps the stage-1 tie winner (id asc -> "a") and never sees
        # the residual reordering.
        payload["query"]["ndocs"] = 1
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["candidate_docs"], 2)
        self.assertEqual([r["doc_id"] for r in report["results"]], ["a"])

    def test_nprobe_larger_than_centroids_probes_all(self):
        payload = {
            "centroids": [[1, 0], [0, 1]],
            "nbits": 1,
            "bucket_cutoffs": [0.0],
            "bucket_weights": [0.0, 0.0],
            "documents": [{"doc_id": "d", "doc_tokens": [[1, 0]]}],
            "query": {"q_tokens": [[1, 0]], "nprobe": 99},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["probed_centroids"], [[0, 1]])
        self.assertEqual(report["candidate_docs"], 1)

    def test_json_flag_before_fixture(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT)) as tmp:
            path = Path(tmp) / "f.json"
            path.write_text(json.dumps(BASE), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", "colbertv2_check.py", "--json", str(path)],
                cwd=ROOT, capture_output=True, text=True,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["candidate_docs"], 1)

    def test_type7_helper_matches_definition(self):
        sys.path.insert(0, str(ROOT))
        try:
            import colbertv2_check as cb

            self.assertEqual(cb.quantile_type7([0, 1, 2, 3, 4], 0.25), 1.0)
            self.assertEqual(cb.quantile_type7([0, 1, 2, 3, 4], 0.5), 2.0)
            self.assertEqual(cb.quantile_type7([0, 1, 2, 3, 4], 0.75), 3.0)
            self.assertAlmostEqual(cb.quantile_type7([0, 1, 2, 3], 0.5), 1.5)
            self.assertAlmostEqual(cb.quantile_type7([0, 1, 2, 3], 0.25), 0.75)
            self.assertEqual(cb.quantile_type7([7], 0.5), 7.0)
        finally:
            sys.path.remove(str(ROOT))

    def test_type7_default_tables_nbits1(self):
        # Four axis unit tokens against the zero centroid; the pooled residual
        # coordinate multiset is [-1,-1,0,0,0,0,1,1].  Type 7 gives the single
        # cutoff q=0.5 -> 0 and mid-quantile weights q=.25/.75 -> -0.25/0.25.
        payload = {
            "centroids": [[0.0, 0.0]],
            "nbits": 1,
            "documents": [
                {"doc_id": "d0", "doc_tokens": [[1, 0]]},
                {"doc_id": "d1", "doc_tokens": [[0, 1]]},
                {"doc_id": "d2", "doc_tokens": [[-1, 0]]},
                {"doc_id": "d3", "doc_tokens": [[0, -1]]},
            ],
            "query": {"q_tokens": [[1.0, 0.0]], "nprobe": 1},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["index"]["bucket_cutoffs"], [0.0])
        self.assertAlmostEqual(report["index"]["bucket_weights"][0], -0.25, places=12)
        self.assertAlmostEqual(report["index"]["bucket_weights"][1], 0.25, places=12)
        by_id = {d["doc_id"]: d for d in report["index"]["documents"]}
        self.assertEqual(by_id["d0"]["tokens"][0]["residual"], "c0")
        self.assertEqual(by_id["d2"]["tokens"][0]["residual"], "40")
        self.assertEqual(by_id["d3"]["tokens"][0]["residual"], "80")

    def test_type7_default_tables_nbits2(self):
        # Same pooled multiset; cutoffs at q=.25/.5/.75 are -0.25/0/0.25.
        payload = {
            "centroids": [[0.0, 0.0]],
            "nbits": 2,
            "documents": [
                {"doc_id": "d0", "doc_tokens": [[1, 0]]},
                {"doc_id": "d1", "doc_tokens": [[0, 1]]},
                {"doc_id": "d2", "doc_tokens": [[-1, 0]]},
                {"doc_id": "d3", "doc_tokens": [[0, -1]]},
            ],
            "query": {"q_tokens": [[1.0, 0.0]]},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        self.assertEqual(
            report["index"]["bucket_cutoffs"], [-0.25, 0.0, 0.25]
        )
        # Mid-quantile levels at q=.125/.375/.625/.875 collapse to the
        # support values for this discrete pool.
        self.assertEqual(
            [round(w, 9) for w in report["index"]["bucket_weights"]],
            [-1.0, 0.0, 0.0, 1.0],
        )

    def test_nbits2_packing_known_codes(self):
        # D=2, codes [1, 3] -> packed bits 01 11 0000 -> 0x70.
        payload = {
            "centroids": [[0.0, 0.0]],
            "nbits": 2,
            "bucket_cutoffs": [-1.0, 0.0, 1.0],
            "bucket_weights": [-2.0, -1.0, 1.0, 2.0],
            "documents": [{"doc_id": "d", "doc_tokens": [[-0.5, 0.5]]}],
            "query": {"q_tokens": [[1.0, 0.0]]},
        }
        rc, report, err = run_cli(payload)
        self.assertEqual(rc, 0, err)
        token = report["index"]["documents"][0]["tokens"][0]
        # Raw [-0.5, 0.5] normalises to ~[-0.7071, 0.7071]; against cutoffs
        # [-1, 0, 1] with boundary-to-upper mapping the codes are [1, 2],
        # packed as bits 01 10 + four zero tail bits -> 0x60.
        self.assertEqual(token["residual"], "60")


class ErrorCodeTests(unittest.TestCase):
    def assert_error(self, payload=None, raw_text=None, code="BAD_FIXTURE", args=()):
        rc, report, err = run_cli(payload=payload, raw_text=raw_text, extra_args=args)
        self.assertEqual(rc, 1, msg=f"expected rc1 for {code}: {err}")
        self.assertEqual(report, {"error": code}, msg=f"code mismatch: {report}")

    def test_missing_file(self):
        proc = subprocess.run(
            [sys.executable, "-B", "colbertv2_check.py", "fixtures/absent.json", "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "BAD_FIXTURE"})

    def test_malformed_json(self):
        self.assert_error(raw_text="{not json", code="BAD_FIXTURE")

    def test_top_level_array(self):
        self.assert_error(raw_text="[]", code="BAD_FIXTURE")

    def test_top_level_scalar(self):
        self.assert_error(raw_text="42", code="BAD_FIXTURE")
        self.assert_error(raw_text='"hello"', code="BAD_FIXTURE")
        self.assert_error(raw_text="null", code="BAD_FIXTURE")

    def test_usage_error_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "colbertv2_check.py"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)
        proc2 = subprocess.run(
            [sys.executable, "-B", "colbertv2_check.py", "x.json", "--bogus"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc2.returncode, 2)

    def test_bad_nbits(self):
        for bad in (0, 3, "1", True, 1.5):
            payload = json.loads(json.dumps(BASE))
            payload["nbits"] = bad
            self.assert_error(payload, code="BAD_NBITS")
        payload = json.loads(json.dumps(BASE))
        del payload["nbits"]
        self.assert_error(payload, code="BAD_NBITS")
        payload = json.loads(json.dumps(BASE))
        del payload["documents"]
        self.assert_error(payload, code="BAD_DOC")
        payload = json.loads(json.dumps(BASE))
        del payload["query"]
        self.assert_error(payload, code="BAD_QUERY")
        payload = json.loads(json.dumps(BASE))
        del payload["centroids"]
        self.assert_error(payload, code="BAD_DIM")

    def test_bad_dim(self):
        payload = json.loads(json.dumps(BASE))
        payload["centroids"] = [[1, 0], [0]]  # ragged
        self.assert_error(payload, code="BAD_DIM")
        payload = json.loads(json.dumps(BASE))
        payload["documents"][0]["doc_tokens"] = [[1, 0, 0]]
        self.assert_error(payload, code="BAD_DIM")
        payload = json.loads(json.dumps(BASE))
        payload["query"]["q_tokens"] = [[1]]
        self.assert_error(payload, code="BAD_DIM")
        payload = json.loads(json.dumps(BASE))
        payload["centroids"][0] = ["x", 0]
        self.assert_error(payload, code="BAD_DIM")

    def test_zero_vector(self):
        payload = json.loads(json.dumps(BASE))
        payload["documents"][0]["doc_tokens"] = [[0, 0]]
        self.assert_error(payload, code="ZERO_VECTOR")
        payload = json.loads(json.dumps(BASE))
        payload["query"]["q_tokens"] = [[0, 0]]
        self.assert_error(payload, code="ZERO_VECTOR")

    def test_bad_buckets(self):
        payload = json.loads(json.dumps(BASE))
        payload["nbits"] = 2
        payload["bucket_cutoffs"] = [0.0]  # need 3 for B=4
        self.assert_error(payload, code="BAD_BUCKETS")
        payload = json.loads(json.dumps(BASE))
        payload["nbits"] = 2
        payload["bucket_cutoffs"] = [-0.4, 0.0, 0.4]
        payload["bucket_weights"] = [0.0, 1.0]  # need 4
        self.assert_error(payload, code="BAD_BUCKETS")
        payload = json.loads(json.dumps(BASE))
        payload["bucket_cutoffs"] = [0.5]  # nbits=1 needs 1 cutoff, but fine length
        # unsorted only matters with >=2 cutoffs; use nbits=2 descending
        payload["nbits"] = 2
        payload["bucket_cutoffs"] = [0.4, 0.0, -0.4]
        self.assert_error(payload, code="BAD_BUCKETS")
        payload = json.loads(json.dumps(BASE))
        payload["bucket_weights"] = [0, "x"]
        self.assert_error(payload, code="BAD_BUCKETS")

    def test_bad_doc(self):
        payload = json.loads(json.dumps(BASE))
        payload["documents"] = {"not": "a list"}
        self.assert_error(payload, code="BAD_DOC")
        payload = json.loads(json.dumps(BASE))
        payload["documents"][0]["doc_id"] = ""
        self.assert_error(payload, code="BAD_DOC")
        payload = json.loads(json.dumps(BASE))
        payload["documents"][1]["doc_id"] = "a"  # duplicate of first
        self.assert_error(payload, code="BAD_DOC")
        payload = json.loads(json.dumps(BASE))
        payload["documents"][0]["doc_tokens"] = "nope"
        self.assert_error(payload, code="BAD_DOC")
        payload = json.loads(json.dumps(BASE))
        payload["documents"][0]["meta"] = [1, 2]
        self.assert_error(payload, code="BAD_DOC")

    def test_bad_query(self):
        payload = json.loads(json.dumps(BASE))
        payload["query"] = []
        self.assert_error(payload, code="BAD_QUERY")
        payload = json.loads(json.dumps(BASE))
        payload["query"]["q_tokens"] = []
        self.assert_error(payload, code="BAD_QUERY")
        payload = json.loads(json.dumps(BASE))
        payload["query"]["q_weights"] = [1, 2]  # one q token
        self.assert_error(payload, code="BAD_QUERY")
        payload = json.loads(json.dumps(BASE))
        payload["query"]["q_weights"] = [-1]
        self.assert_error(payload, code="BAD_QUERY")
        for bad in (0, -1, "1", True):
            payload = json.loads(json.dumps(BASE))
            payload["query"]["nprobe"] = bad
            self.assert_error(payload, code="BAD_QUERY")
        for bad in (-1, "1", True):
            payload = json.loads(json.dumps(BASE))
            payload["query"]["k"] = bad
            self.assert_error(payload, code="BAD_QUERY")
        for bad in (-1, "1", True):
            payload = json.loads(json.dumps(BASE))
            payload["query"]["ndocs"] = bad
            self.assert_error(payload, code="BAD_QUERY")
        payload = json.loads(json.dumps(BASE))
        payload["query"]["filter"] = [("shelf", "x")]
        self.assert_error(payload, code="BAD_QUERY")


if __name__ == "__main__":
    unittest.main(verbosity=2)
