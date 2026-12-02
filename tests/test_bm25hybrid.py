"""Unit tests for bm25hybrid.

Covers the CLI contract from README.md plus the completed pipeline:

* Lucene BM25Similarity scoring (``1 +`` IDF, tf saturation, SmallFloat
  8-bit length quantization, raw-length ``avgdl``);
* weighted multi-route Reciprocal Rank Fusion with competition ranks,
  tied scores, missing routes/docs and input validation;
* greedy MMR reranking with min-max normalized relevance and
  zero-vector-safe cosine similarity.
"""
import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bm25hybrid import (  # noqa: E402
    RankError,
    byte4_to_int,
    int_to_byte4,
    rank_case,
)
from bm25hybrid.ranker import (  # noqa: E402
    _competition_ranks,
    _cosine_similarity,
    _mmr_rerank,
)


def load_fixture(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


class TestBm25Hybrid(unittest.TestCase):
    """Original smoke tests (kept byte-for-byte in intent)."""

    def test_simple_bm25_order(self):
        payload = load_fixture("simple_bm25.json")
        res = rank_case(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["avgdl"], 5.0)
        ids = [item["doc_id"] for item in res["bm25_ranking"]]
        self.assertEqual(ids, ["d1", "d2"])
        self.assertEqual([item["doc_id"] for item in res["final_ranking"]], ["d1", "d2"])

    def test_cli_outputs_json_array(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "rag_rank.py"), "fixtures/simple_bm25.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"])
        self.assertEqual(data[0]["name"], "simple_bm25")


class TestByte4Codec(unittest.TestCase):
    """Lucene SmallFloat-style 8-bit length norm quantization."""

    def test_readme_example_small_length_identity(self):
        # README output contract: length 4 -> norm_byte 4 -> quantized 4.
        self.assertEqual(int_to_byte4(4), 4)
        self.assertEqual(byte4_to_int(4), 4)

    def test_exact_region_round_trips(self):
        for n in range(0, 16):
            code = int_to_byte4(n)
            self.assertIsInstance(code, int)
            self.assertEqual(code, n)
            self.assertEqual(byte4_to_int(code), n)

    def test_fixture_quantization_values(self):
        # The hybrid fixture lengths exercise the 4-mantissa-bit grid.
        self.assertEqual((int_to_byte4(40), byte4_to_int(int_to_byte4(40))), (84, 40))
        self.assertEqual((int_to_byte4(41), byte4_to_int(int_to_byte4(41))), (84, 40))
        # 40 and 41 collapse to the same norm byte / quantized length.
        self.assertEqual(int_to_byte4(40), int_to_byte4(41))
        self.assertEqual(
            byte4_to_int(int_to_byte4(40)), byte4_to_int(int_to_byte4(41)), 40
        )
        self.assertEqual((int_to_byte4(100), byte4_to_int(int_to_byte4(100))), (105, 100))
        self.assertEqual((int_to_byte4(55), byte4_to_int(int_to_byte4(55))), (91, 54))
        self.assertEqual((int_to_byte4(1000), byte4_to_int(int_to_byte4(1000))), (159, 992))

    def test_quantization_is_monotonic_and_close(self):
        # Within the normal 4-exponent-nibble range the grid error is < 1/16.
        for n in [16, 17, 31, 32, 33, 63, 64, 100, 127, 128, 200, 500, 1000, 4096, 65535]:
            q = byte4_to_int(int_to_byte4(n))
            self.assertGreaterEqual(q, 0)
            self.assertLessEqual(q, n)
            # Truncation to 5 significant bits loses < 1/16 of the value.
            self.assertGreaterEqual(q, int(n * 0.93))

    def test_saturation_and_negative(self):
        self.assertEqual(int_to_byte4(-5), 0)
        self.assertEqual(int_to_byte4(0), 0)
        self.assertEqual(int_to_byte4(10**12), 255)
        self.assertEqual(byte4_to_int(255), 63488)
        with self.assertRaises(RankError):
            int_to_byte4("not-an-int")
        with self.assertRaises(RankError):
            byte4_to_int(True)


class TestLuceneBm25(unittest.TestCase):
    def _case(self, corpus, query=("q",), bm25=None):
        payload = {"name": "t", "query": list(query), "corpus": corpus}
        if bm25 is not None:
            payload["bm25"] = bm25
        return rank_case(payload)

    def test_lucene_idf_with_plus_one(self):
        # N=2, df=1 -> idf = log(1 + (2-1+0.5)/(1+0.5)) = log 2.
        res = self._case(
            [
                {"doc_id": "a", "tokens": ["q"], "length": 1},
                {"doc_id": "b", "tokens": ["other"], "length": 1},
            ],
            bm25={"k1": 0.0},
        )
        self.assertEqual(res["avgdl"], 1.0)
        self.assertEqual(len(res["bm25_ranking"]), 1)
        self.assertEqual(res["bm25_ranking"][0]["doc_id"], "a")
        self.assertAlmostEqual(res["bm25_ranking"][0]["score"], math.log(2), places=5)

    def test_idf_always_positive_when_term_present_everywhere(self):
        # The old-style IDF went negative for df == N; Lucene's 1+ form
        # stays strictly positive.
        res = self._case(
            [{"doc_id": f"d{i}", "tokens": ["q"], "length": 4} for i in range(3)],
            bm25={"k1": 0.0},
        )
        scores = [item["score"] for item in res["bm25_ranking"]]
        self.assertEqual(len(scores), 3)
        self.assertTrue(all(s > 0 for s in scores))
        expected = math.log(1.0 + 0.5 / 3.5)
        self.assertAlmostEqual(scores[0], round(expected, 6), places=6)

    def test_duplicate_query_terms_accumulate(self):
        # Single-document corpus (N=df=1): Lucene IDF = log(1 + 0.5/1.5).
        single = self._case(
            [{"doc_id": "a", "tokens": ["q"], "length": 1}],
            query=["q"],
            bm25={"k1": 0.0},
        )
        doubled = self._case(
            [{"doc_id": "a", "tokens": ["q"], "length": 1}],
            query=["q", "q"],
            bm25={"k1": 0.0},
        )
        expected_idf = math.log(1.0 + 0.5 / 1.5)
        self.assertAlmostEqual(single["bm25_ranking"][0]["score"], expected_idf, places=6)
        self.assertAlmostEqual(
            doubled["bm25_ranking"][0]["score"], 2.0 * expected_idf, places=6
        )

    def test_tf_saturation_differs_from_raw_freq_stacking(self):
        # With k1=1.2 a term appearing twice does not double the saturated
        # contribution (Lucene tf saturation).
        once = self._case(
            [{"doc_id": "a", "tokens": ["q"], "length": 10}],
            bm25={"k1": 1.2, "b": 0.75},
        )
        twice = self._case(
            [{"doc_id": "a", "tokens": ["q", "q"], "length": 10}],
            bm25={"k1": 1.2, "b": 0.75},
        )
        s1 = once["bm25_ranking"][0]["score"]
        s2 = twice["bm25_ranking"][0]["score"]
        self.assertLess(s2, 2.0 * s1)
        self.assertGreater(s2, s1)

    def test_hybrid_fixture_bm25_order_and_quantization_tie(self):
        res = rank_case(load_fixture("hybrid_mmr.json"))
        self.assertTrue(res["valid"])
        self.assertEqual(res["avgdl"], 247.2)  # raw lengths, not quantized
        ids = [item["doc_id"] for item in res["bm25_ranking"]]
        self.assertEqual(ids, ["doc_a", "doc_b", "doc_c", "doc_d", "doc_e"])
        # Identical tfs + quantized length 40 (40/41 collapse) => exact tie.
        top = res["bm25_ranking"][:2]
        self.assertEqual(top[0]["score"], top[1]["score"])
        self.assertEqual(top[0]["score"], 2.016556)
        self.assertEqual([item["rank"] for item in res["bm25_ranking"]], [1, 2, 3, 4, 5])
        meta = {m["doc_id"]: m for m in res["docs_meta"]}
        self.assertEqual(meta["doc_a"]["norm_byte"], 84)
        self.assertEqual(meta["doc_b"]["norm_byte"], 84)
        self.assertEqual(meta["doc_d"]["quantized_length"], 992)


class TestRrfFusion(unittest.TestCase):
    def test_simple_fixture_rrf_is_pure_bm25_positions(self):
        res = rank_case(load_fixture("simple_bm25.json"))
        rrf = [(i["doc_id"], i["rank"], i["score"]) for i in res["rrf_ranking"]]
        self.assertEqual(rrf, [("d1", 1, 0.016393), ("d2", 2, 0.016129)])

    def test_hybrid_fixture_rrf_scores_and_order(self):
        res = rank_case(load_fixture("hybrid_mmr.json"))
        rrf = [(i["doc_id"], i["rank"], i["score"]) for i in res["rrf_ranking"]]
        self.assertEqual(
            rrf,
            [
                ("doc_a", 1, 0.053285),
                ("doc_c", 2, 0.052797),
                ("doc_b", 3, 0.040719),
                ("doc_e", 4, 0.038822),
                ("doc_d", 5, 0.028528),
            ],
        )

    def test_competition_rank_helper(self):
        entries = [
            {"score": 0.9},
            {"score": 0.8},
            {"score": 0.8},
            {"score": 0.7},
        ]
        _competition_ranks(entries)
        self.assertEqual([e["rank"] for e in entries], [1, 2, 2, 4])

    def test_end_to_end_competition_ranks_1224(self):
        # No BM25 hits (query term absent); two swapped extra routes create
        # an exact fused-score tie for y/z -> competition ranks 1,2,2,4.
        payload = {
            "name": "tie",
            "query": ["nomatch"],
            "corpus": [
                {"doc_id": "x", "tokens": ["t"], "length": 4},
                {"doc_id": "y", "tokens": ["t"], "length": 4},
                {"doc_id": "z", "tokens": ["t"], "length": 4},
                {"doc_id": "w", "tokens": ["t"], "length": 4},
            ],
            "extra_rankings": [
                {"name": "r1", "weight": 1.0, "ranking": [
                    {"doc_id": "x", "score": 1}, {"doc_id": "y", "score": 1},
                    {"doc_id": "z", "score": 1}, {"doc_id": "w", "score": 1}]},
                {"name": "r2", "weight": 1.0, "ranking": [
                    {"doc_id": "x", "score": 1}, {"doc_id": "z", "score": 1},
                    {"doc_id": "y", "score": 1}, {"doc_id": "w", "score": 1}]},
            ],
            "rrf": {"k": 1},
            "mmr": {"enabled": False, "top_k": 4},
        }
        res = rank_case(payload)
        rrf = [(i["doc_id"], i["rank"], i["score"]) for i in res["rrf_ranking"]]
        self.assertEqual(
            rrf,
            [
                ("x", 1, 1.0),
                ("y", 2, 0.583333),
                ("z", 2, 0.583333),
                ("w", 4, 0.4),
            ],
        )
        # Disabled MMR returns the fused entries (same ranks/scores).
        self.assertEqual(
            [(i["doc_id"], i["rank"]) for i in res["final_ranking"]],
            [("x", 1), ("y", 2), ("z", 2), ("w", 4)],
        )

    def test_doc_missing_from_bm25_route_enters_via_extra_route(self):
        # "单路缺失": b only appears in the extra route; weighted RRF still
        # fuses it and the larger route weight can lift it to the top.
        payload = {
            "name": "missing-route",
            "query": ["q"],
            "corpus": [
                {"doc_id": "a", "tokens": ["q"], "length": 1},
                {"doc_id": "b", "tokens": ["other"], "length": 1},
            ],
            "extra_rankings": [
                {"name": "dense", "weight": 2.0, "ranking": [
                    {"doc_id": "b", "score": 0.9}]}
            ],
            "rrf": {"k": 60, "bm25_weight": 1.0},
            "mmr": {"enabled": False, "top_k": 2},
        }
        res = rank_case(payload)
        self.assertEqual(
            [(i["doc_id"], i["score"]) for i in res["rrf_ranking"]],
            [("b", 0.032787), ("a", 0.016393)],
        )

    def test_extra_rankings_omitted_and_empty_are_equivalent(self):
        base = {
            "query": ["q"],
            "corpus": [{"doc_id": "a", "tokens": ["q"], "length": 3}],
            "rrf": {"k": 60},
            "mmr": {"enabled": False, "top_k": 1},
        }
        r1 = rank_case(base)
        base["extra_rankings"] = []
        r2 = rank_case(base)
        self.assertEqual(r1["rrf_ranking"], r2["rrf_ranking"])


class TestMmr(unittest.TestCase):
    def test_cosine_zero_vector_safe(self):
        self.assertEqual(_cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0)
        self.assertAlmostEqual(_cosine_similarity([1.0, 1.0], [1.0, 1.0]), 1.0)
        self.assertEqual(_cosine_similarity([1.0, 0.0], [0.0, 0.0]), 0.0)
        self.assertEqual(_cosine_similarity([0.0, 0.0], [1.0, 0.0]), 0.0)
        self.assertEqual(_cosine_similarity(None, [1.0, 0.0]), 0.0)
        self.assertEqual(_cosine_similarity([], [1.0, 0.0]), 0.0)

    def test_mmr_drops_near_duplicate_for_diversity(self):
        # a and b share the same vector; b has lower relevance.  With
        # lambda=0.6 the diversity penalty makes b lose to orthogonal c.
        rrf_entries = [
            {"doc_id": "a", "rank": 1, "score": 1.0},
            {"doc_id": "b", "rank": 2, "score": 0.5},
            {"doc_id": "c", "rank": 3, "score": 0.0},
        ]
        embeddings = {
            "a": [1.0, 0.0],
            "b": [1.0, 0.0],
            "c": [0.0, 1.0],
        }
        out = _mmr_rerank(rrf_entries, embeddings, 0.6, 2)
        self.assertEqual([(i["doc_id"], i["rank"]) for i in out], [("a", 1), ("c", 2)])
        self.assertEqual(out[0]["score"], 0.6)
        self.assertEqual(out[1]["score"], 0.0)

    def test_mmr_constant_relevance_uses_doc_id_tiebreak(self):
        rrf_entries = [
            {"doc_id": "a", "rank": 1, "score": 0.01},
            {"doc_id": "b", "rank": 2, "score": 0.01},
            {"doc_id": "c", "rank": 3, "score": 0.01},
        ]
        embeddings = {"a": [1.0, 0.0], "b": [0.0, 1.0], "c": [0.0, 0.0]}
        out = _mmr_rerank(rrf_entries, embeddings, 0.5, 2)
        self.assertEqual([i["doc_id"] for i in out], ["a", "b"])

    def test_mmr_empty_candidates(self):
        self.assertEqual(_mmr_rerank([], {}, 0.5, 3), [])

    def test_empty_hit_case_is_valid_with_empty_rankings(self):
        # Query matches nothing and there are no extra routes: the pipeline
        # must return valid=True with empty lists even when MMR is enabled.
        payload = {
            "query": ["zzz-no-match"],
            "corpus": [{"doc_id": "a", "tokens": ["hello", "world"], "length": 2}],
            "mmr": {"enabled": True, "lambda": 0.6, "top_k": 3},
        }
        res = rank_case(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["bm25_ranking"], [])
        self.assertEqual(res["rrf_ranking"], [])
        self.assertEqual(res["final_ranking"], [])
        json.dumps(res)  # serializable

    def test_hybrid_fixture_mmr_dedups_near_duplicate(self):
        res = rank_case(load_fixture("hybrid_mmr.json"))
        final = res["final_ranking"]
        # doc_a and doc_b are near-identical embeddings; MMR keeps the three
        # orthogonal directions (a=x, c=y, e=z) and the zero-vector doc_d,
        # dropping doc_b despite its strong lexical/fusion scores.
        self.assertEqual([i["doc_id"] for i in final], ["doc_a", "doc_c", "doc_e", "doc_d"])
        self.assertEqual([i["rank"] for i in final], [1, 2, 3, 4])
        self.assertAlmostEqual(final[0]["score"], 0.6, places=6)
        self.assertAlmostEqual(final[1]["score"], 0.588173, places=6)
        self.assertAlmostEqual(final[2]["score"], 0.249481, places=6)
        self.assertEqual(final[3]["score"], 0.0)

    def test_mmr_disabled_truncates(self):
        payload = {
            "query": ["q"],
            "corpus": [{"doc_id": f"d{i}", "tokens": ["q"], "length": 1} for i in range(4)],
            "mmr": {"enabled": False, "top_k": 2},
        }
        res = rank_case(payload)
        self.assertEqual(len(res["final_ranking"]), 2)
        self.assertEqual(
            [i["doc_id"] for i in res["final_ranking"]],
            [i["doc_id"] for i in res["rrf_ranking"][:2]],
        )


class TestInputValidation(unittest.TestCase):
    VALID = {
        "name": "valid",
        "query": ["q"],
        "corpus": [{"doc_id": "a", "tokens": ["q", "q"], "length": 4}],
        "bm25": {"k1": 1.2, "b": 0.75},
        "rrf": {"k": 60, "bm25_weight": 1.0},
        "mmr": {"enabled": False, "lambda": 0.5, "top_k": 1},
    }

    def _assert_invalid(self, mutate):
        payload = json.loads(json.dumps(self.VALID))  # deep copy via JSON
        mutate(payload)
        with self.assertRaises(RankError):
            rank_case(payload)

    def test_valid_payload_passes_and_is_json_serializable(self):
        res = rank_case(json.loads(json.dumps(self.VALID)))
        self.assertTrue(res["valid"])
        json.dumps(res, ensure_ascii=False)  # must not raise

    def test_integral_float_integer_fields_accepted(self):
        payload = json.loads(json.dumps(self.VALID))
        payload["mmr"]["top_k"] = 1.0
        payload["corpus"][0]["length"] = 4.0
        res = rank_case(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["docs_meta"][0]["length"], 4)
        self.assertEqual(len(res["final_ranking"]), 1)

    def test_non_integral_float_top_k_rejected(self):
        payload = json.loads(json.dumps(self.VALID))
        payload["mmr"]["top_k"] = 1.5
        with self.assertRaises(RankError):
            rank_case(payload)

    def test_top_level_and_query(self):
        with self.assertRaises(RankError):
            rank_case([1, 2, 3])
        self._assert_invalid(lambda p: p.update(query=[]))
        self._assert_invalid(lambda p: p.update(query=None))
        self._assert_invalid(lambda p: p.update(query=["ok", 3]))

    def test_corpus_shape_and_ids(self):
        self._assert_invalid(lambda p: p.update(corpus=[]))
        self._assert_invalid(lambda p: p.update(corpus=None))
        self._assert_invalid(lambda p: p["corpus"].append({"doc_id": "a", "tokens": ["q"]}))
        self._assert_invalid(lambda p: p["corpus"][0].update(doc_id=7))
        self._assert_invalid(lambda p: p["corpus"][0].update(length=0))
        self._assert_invalid(lambda p: p["corpus"][0].update(length=2147483648))
        self._assert_invalid(lambda p: p["corpus"][0].update(length=1))  # < sum(tf)=2? tf q=2
        self._assert_invalid(lambda p: p["corpus"][0].update(term_freqs={"q": -1}))
        self._assert_invalid(lambda p: p["corpus"][0].update(tokens=["q", 1]))

    def test_bm25_rrf_mmr_ranges(self):
        self._assert_invalid(lambda p: p.update(bm25=[]))
        self._assert_invalid(lambda p: p["bm25"].update(k1=-0.1))
        self._assert_invalid(lambda p: p["bm25"].update(k1="x"))
        self._assert_invalid(lambda p: p["bm25"].update(b=1.5))
        self._assert_invalid(lambda p: p["bm25"].update(b=-0.01))
        self._assert_invalid(lambda p: p["rrf"].update(k=0))
        self._assert_invalid(lambda p: p["rrf"].update(k=-2))
        self._assert_invalid(lambda p: p["rrf"].update(bm25_weight=-1))
        self._assert_invalid(lambda p: p["mmr"].update(enabled="yes"))
        self._assert_invalid(lambda p: p["mmr"].update(**{"lambda": 1.1}))
        self._assert_invalid(lambda p: p["mmr"].update(**{"lambda": -0.1}))
        self._assert_invalid(lambda p: p["mmr"].update(top_k=0))
        self._assert_invalid(lambda p: p["mmr"].update(top_k=1.5))

    def test_extra_rankings_validation(self):
        bad_unknown = json.loads(json.dumps(self.VALID))
        bad_unknown["extra_rankings"] = [
            {"name": "r", "weight": 1, "ranking": [{"doc_id": "ghost", "score": 1}]}
        ]
        with self.assertRaises(RankError):
            rank_case(bad_unknown)

        bad_dup = json.loads(json.dumps(self.VALID))
        bad_dup["extra_rankings"] = [
            {"name": "r", "weight": 1, "ranking": [
                {"doc_id": "a", "score": 1}, {"doc_id": "a", "score": 2}]}
        ]
        with self.assertRaises(RankError):
            rank_case(bad_dup)

        self._assert_invalid(lambda p: p.update(extra_rankings="nope"))

        negative_weight = json.loads(json.dumps(self.VALID))
        negative_weight["extra_rankings"] = [
            {"name": "r", "weight": -1, "ranking": []}
        ]
        with self.assertRaises(RankError):
            rank_case(negative_weight)

        bad_score = json.loads(json.dumps(self.VALID))
        bad_score["extra_rankings"] = [
            {"name": "r", "weight": 1, "ranking": [{"doc_id": "a", "score": "x"}]}
        ]
        with self.assertRaises(RankError):
            rank_case(bad_score)

    def test_embedding_validation(self):
        mismatch = json.loads(json.dumps(self.VALID))
        mismatch["corpus"] = [
            {"doc_id": "a", "tokens": ["q"], "embedding": [1.0, 0.0]},
            {"doc_id": "b", "tokens": ["q"], "embedding": [1.0]},
        ]
        with self.assertRaises(RankError):
            rank_case(mismatch)

        nan_vec = json.loads(json.dumps(self.VALID))
        nan_vec["corpus"][0]["embedding"] = [float("nan"), 0.0]
        with self.assertRaises(RankError):
            rank_case(nan_vec)

        empty_vec = json.loads(json.dumps(self.VALID))
        empty_vec["corpus"][0]["embedding"] = []
        with self.assertRaises(RankError):
            rank_case(empty_vec)


class TestCliContract(unittest.TestCase):
    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "rag_rank.py"), *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )

    def test_no_args_exits_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Usage", proc.stderr)

    def test_missing_file_emits_invalid_envelope_and_exits_1(self):
        proc = self._run_cli("fixtures/does_not_exist_case.json")
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        entry = data[0]
        self.assertEqual(entry["name"], "does_not_exist_case")
        self.assertFalse(entry["valid"])
        self.assertIsInstance(entry["error"], str)
        self.assertTrue(entry["error"])
        self.assertIsNone(entry["avgdl"])
        self.assertEqual(entry["docs_meta"], [])
        self.assertEqual(entry["bm25_ranking"], [])
        self.assertEqual(entry["rrf_ranking"], [])
        self.assertEqual(entry["final_ranking"], [])

    def test_multiple_files_preserve_argument_order_and_exit_0(self):
        proc = self._run_cli("fixtures/simple_bm25.json", "fixtures/hybrid_mmr.json")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual([item["name"] for item in data], ["simple_bm25", "hybrid_mmr"])
        self.assertTrue(all(item["valid"] for item in data))

    def test_hybrid_cli_headline_output(self):
        proc = self._run_cli("fixtures/hybrid_mmr.json")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 1)
        res = data[0]
        self.assertTrue(res["valid"])
        self.assertEqual(
            [i["doc_id"] for i in res["final_ranking"]],
            ["doc_a", "doc_c", "doc_e", "doc_d"],
        )
        # Every ranking entry uses the stable three-key schema.
        for key in ("bm25_ranking", "rrf_ranking", "final_ranking"):
            for entry in res[key]:
                self.assertEqual(set(entry.keys()), {"doc_id", "rank", "score"})
        for meta in res["docs_meta"]:
            self.assertEqual(set(meta.keys()), {"doc_id", "length", "norm_byte", "quantized_length"})


if __name__ == "__main__":
    unittest.main()

