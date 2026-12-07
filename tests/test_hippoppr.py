import json
import shutil
import subprocess
import sys
import tempfile
import unittest  # noqa: E401
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hippoppr import run_file, retrieve, FixtureError  # noqa: E402
from hippoppr import engine as eng  # noqa: E402

FIXTURES = ROOT / "fixtures"
STRICT_FIXTURE = FIXTURES / "strict_hippoppr.json"
BASIC_FIXTURE = FIXTURES / "basic_hippoppr.json"
CHECKER = ROOT / "hippoppr_check.py"


def base_fixture():
    """A small valid fixture exercising triples, synonyms, mentions, priors."""
    return {
        "name": "unit_base",
        "entities": ["a", "b", "c"],
        "passages": {"p1": {"a": 2}, "p2": {"b": 1, "c": 0}},
        "triples": [["a", "rel", "b", 1]],
        "synonyms": [["a", "b", 0.9]],
        "query": {"seeds": {"a": 1}, "priors": {"p1": 1}},
        "options": {"top_k": 5},
    }


def expect_error_code(testcase, code, mutate):
    data = base_fixture()
    mutate(data)
    with testcase.assertRaises(FixtureError) as ctx:
        retrieve(data)
    testcase.assertEqual(ctx.exception.code, code,
                         msg=f"expected {code}, got {ctx.exception.code!r}")


class BasicTests(unittest.TestCase):
    def test_basic_fixture_ranks_notes_first(self):
        report = run_file(str(BASIC_FIXTURE))
        self.assertTrue(report["converged"])
        self.assertEqual([row["doc_id"] for row in report["results"]], ["p_notes", "p_byron", "p_engine"])

    def test_missing_argument_exits_2(self):
        proc = subprocess.run([sys.executable, "-B", str(CHECKER)], capture_output=True)
        self.assertEqual(proc.returncode, 2)


class StrictContractReplayTests(unittest.TestCase):
    """The strict fixture replay must match the README contract exactly."""

    @classmethod
    def setUpClass(cls):
        cls.report = run_file(str(STRICT_FIXTURE))

    def test_replay_succeeds_without_error(self):
        self.assertIsNone(self.report["error"])
        self.assertEqual(self.report["name"], "curie_multihop")

    def test_graph_counts_after_exclusion_and_cleanup(self):
        # d_draft is removed before graph build: 9 entities + 6 live passages.
        self.assertEqual(self.report["nodes"], 15)
        # 8 positive entity/entity pairs + 12 entity/passage pairs = 40
        # positive directed edges (aggregated, zero/self edges dropped).
        self.assertEqual(self.report["edges"], 40)
        # d_scan is the only empty passage and has no surviving edges.
        self.assertEqual(self.report["dangling"], ["d_scan"])

    def test_iteration_converges_at_46_steps(self):
        self.assertTrue(self.report["converged"])
        self.assertEqual(self.report["iterations"], 46)

    def test_personalization_components(self):
        # p = 0.8 * seed_dist(radioactivity .75, pierre .25, isotope 0)
        #     + 0.2 * prior_dist(d_scan .5, d_nobel .5)
        # Excluded d_draft prior (weight 5) is ignored; zero seed isotope is
        # not a positive component. Tied 0.1 components sort id ascending.
        self.assertEqual(self.report["seeds"], [
            {"id": "radioactivity", "weight": 0.6},
            {"id": "pierre", "weight": 0.2},
            {"id": "d_nobel", "weight": 0.1},
            {"id": "d_scan", "weight": 0.1},
        ])

    def test_result_order_scores_and_tiebreaks(self):
        self.assertEqual(self.report["results"], [
            {"rank": 1, "doc_id": "d_nobel", "score": 0.057448},
            {"rank": 2, "doc_id": "d_scan", "score": 0.042553},
            {"rank": 3, "doc_id": "d_polonium", "score": 0.024496},
            {"rank": 4, "doc_id": "d_radium", "score": 0.024496},
            {"rank": 5, "doc_id": "d_sorbonne", "score": 0.003749},
            {"rank": 6, "doc_id": "d_warsaw", "score": 0.003749},
        ])
        # top_k=6 but only six non-excluded passages exist.
        self.assertEqual([r["rank"] for r in self.report["results"]], [1, 2, 3, 4, 5, 6])

    def test_report_has_all_contract_keys(self):
        for key in ("name", "error", "nodes", "converged", "iterations",
                     "edges", "dangling", "seeds", "results"):
            self.assertIn(key, self.report)

    def test_strict_cli_exits_zero_and_prints_json(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(CHECKER), "--json", str(STRICT_FIXTURE)],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["results"][0]["doc_id"], "d_nobel")


class GraphBuildingTests(unittest.TestCase):
    def test_parallel_relations_between_pair_aggregate_total_strength(self):
        data = {
            "name": "agg",
            "entities": ["a", "b"],
            "passages": {"p": {"a": 1}},
            "triples": [["a", "rel", "b", 1.5], ["a", "rel", "b", 0.5]],
            "query": {"seeds": {"a": 1}},
        }
        ctx = eng._validate_fixture(data)
        adj = eng.build_graph(ctx)
        self.assertAlmostEqual(adj["a"]["b"], 2.0)
        self.assertAlmostEqual(adj["b"]["a"], 2.0)

    def test_self_loops_are_dropped(self):
        data = {
            "name": "selfloop",
            "entities": ["a"],
            "passages": {"p": {"a": 1}},
            "triples": [["a", "decays_to", "a", 3]],
            "query": {"seeds": {"a": 1}},
        }
        report = retrieve(data)
        ctx = eng._validate_fixture(data)
        adj = eng.build_graph(ctx)
        self.assertNotIn("a", adj["a"])
        # Only the bidirectional a <-> p mention pair survives (2 directed).
        self.assertEqual(report["edges"], 2)
        self.assertEqual(report["dangling"], [])

    def test_zero_weight_edges_are_dropped_without_division_error(self):
        # Regression for the strict fixture crash: an all-zero outgoing row
        # used to make the normalization divide by zero.
        data = {
            "name": "zero",
            "entities": ["a", "z"],
            "passages": {"p": {"a": 1, "z": 0}},
            "triples": [["a", "rel", "z", 0]],
            "query": {"seeds": {"a": 1}},
        }
        report = retrieve(data)
        self.assertIsNone(report["error"])
        self.assertEqual(report["edges"], 2)  # only a <-> p mention edges
        self.assertEqual(report["dangling"], ["z"])

    def test_synonym_threshold_is_inclusive(self):
        def build(score, threshold):
            return {
                "name": "syn",
                "entities": ["a", "b"],
                "passages": {"pa": {"a": 1}, "pb": {"b": 1}},
                "synonyms": [["a", "b", score]],
                "query": {"seeds": {"a": 1}},
                "options": {"synonym_threshold": threshold},
            }

        at_boundary = retrieve(build(0.5, 0.5))
        # 4 mention directed edges + 2 synonym directed edges.
        self.assertEqual(at_boundary["edges"], 6)

        below = retrieve(build(0.49, 0.5))
        self.assertEqual(below["edges"], 4)
        self.assertEqual(below["dangling"], [])  # b still links to pb

    def test_directed_option_orientes_only_triples(self):
        data = {
            "name": "dir",
            "entities": ["a", "b"],
            "passages": {},
            "triples": [["a", "rel", "b", 1]],
            "query": {"seeds": {"a": 1}},
            "options": {"directed": True},
        }
        report = retrieve(data)
        self.assertEqual(report["edges"], 1)
        self.assertEqual(report["dangling"], ["b"])

        data["options"]["directed"] = False
        undirected = retrieve(data)
        self.assertEqual(undirected["edges"], 2)
        self.assertEqual(undirected["dangling"], [])

    def test_mention_counts_create_bidirectional_weighted_edges(self):
        data = {
            "name": "mentions",
            "entities": ["a"],
            "passages": {"p": {"a": 3}},
            "query": {"seeds": {"a": 1}},
        }
        ctx = eng._validate_fixture(data)
        adj = eng.build_graph(ctx)
        self.assertEqual(adj["a"]["p"], 3)
        self.assertEqual(adj["p"]["a"], 3)
        self.assertEqual(eng.personalization(ctx)["a"], 1.0)


class PersonalizationAndIterationTests(unittest.TestCase):
    def test_mixture_respects_passage_weight_factor_share(self):
        data = {
            "name": "mix",
            "entities": ["s"],
            "passages": {"d1": {"s": 1}},
            "query": {"seeds": {"s": 2}, "priors": {"d1": 3}},
            "options": {"passage_weight_factor": 0.25, "top_k": 1},
        }
        report = retrieve(data)
        # seed distribution is {s: 1}, prior distribution is {d1: 1};
        # p = 0.75*seed + 0.25*prior.
        self.assertEqual(report["seeds"], [
            {"id": "s", "weight": 0.75},
            {"id": "d1", "weight": 0.25},
        ])

    def test_no_priors_uses_seed_distribution(self):
        data = {
            "name": "seed_only",
            "entities": ["a", "b"],
            "passages": {"pa": {"a": 1}, "pb": {"b": 1}},
            "triples": [["a", "rel", "b"]],
            "query": {"seeds": {"a": 4, "b": 1}},
        }
        report = retrieve(data)
        self.assertEqual(report["seeds"], [
            {"id": "a", "weight": 0.8},
            {"id": "b", "weight": 0.2},
        ])

    def test_excluded_doc_removed_before_graph_and_prior_ignored(self):
        data = {
            "name": "exclude",
            "entities": ["a"],
            "passages": {"keep": {"a": 1}, "drop": {"a": 100}},
            "query": {"seeds": {"a": 1}, "priors": {"drop": 10, "keep": 1}},
            "options": {"exclude_docs": ["drop"], "passage_weight_factor": 0.5},
        }
        report = retrieve(data)
        self.assertEqual(report["nodes"], 2)  # entity a + keep only
        self.assertEqual(report["dangling"], [])
        self.assertNotIn("drop", [item["id"] for item in report["seeds"]])
        # Only the keep prior survives: p[a] = p[keep] = 0.5.
        self.assertEqual(report["seeds"], [
            {"id": "a", "weight": 0.5},
            {"id": "keep", "weight": 0.5},
        ])
        self.assertEqual([r["doc_id"] for r in report["results"]], ["keep"])

    def test_dangling_mass_restarts_on_p_never_uniform(self):
        # Regression for "孤立实体或空段落一多，分数就漂向无关段落":
        # d_void is an empty (dangling) passage carrying prior mass; the
        # unrelated irrel/d_irrel component is disconnected from p. Uniform
        # dangling redistribution would give d_irrel positive score; routing
        # dangling mass through p leaves the disconnected component at zero.
        data = {
            "name": "dangle_drift",
            "entities": ["seed", "irrel"],
            "passages": {
                "d_rel": {"seed": 10},
                "d_void": {},
                "d_irrel": {"irrel": 1},
            },
            "query": {"seeds": {"seed": 1}, "priors": {"d_void": 10}},
            "options": {"damping": 0.5, "passage_weight_factor": 0.5,
                        "tol": 1e-12, "max_iter": 300, "top_k": 3},
        }
        report = retrieve(data)
        scores = {row["doc_id"]: row["score"] for row in report["results"]}
        self.assertTrue(report["converged"])
        self.assertEqual(report["dangling"], ["d_void"])
        self.assertEqual(scores["d_irrel"], 0.0)
        self.assertGreater(scores["d_rel"], 0.0)
        self.assertGreater(scores["d_void"], 0.0)
        # Fixed point (d=alpha=0.5, p_seed=p_dvoid=0.5):
        # r[d_void] = 1/3, r[d_rel] = 2/9, r[d_irrel] = 0.
        self.assertEqual([r["doc_id"] for r in report["results"]],
                         ["d_void", "d_rel", "d_irrel"])
        self.assertAlmostEqual(scores["d_void"], 1 / 3, places=6)
        self.assertAlmostEqual(scores["d_rel"], 2 / 9, places=6)

    def test_iteration_preserves_unit_mass_and_restarts_only_on_p(self):
        data = base_fixture()
        ctx = eng._validate_fixture(data)
        adj = eng.build_graph(ctx)
        p = eng.personalization(ctx)
        rank, iterations, converged, _res = eng.iterate_ppr(adj, p, ctx["opts"])
        self.assertLessEqual(iterations, ctx["opts"]["max_iter"])
        self.assertTrue(converged)
        self.assertAlmostEqual(sum(rank.values()), 1.0, places=12)

        # Dangling/isolated nodes carrying no p mass must stay exactly zero and
        # the mass-conservation invariant must hold on a dangling-heavy graph.
        dangling_data = {
            "name": "mass",
            "entities": ["a", "x"],
            "passages": {"empty": {}, "pa": {"a": 1}},
            "query": {"seeds": {"a": 1}, "priors": {"empty": 1}},
            "options": {"passage_weight_factor": 0.5, "tol": 1e-12},
        }
        ctx2 = eng._validate_fixture(dangling_data)
        adj2 = eng.build_graph(ctx2)
        p2 = eng.personalization(ctx2)
        rank2, _it, conv2, _r = eng.iterate_ppr(adj2, p2, ctx2["opts"])
        self.assertTrue(conv2)
        self.assertAlmostEqual(sum(rank2.values()), 1.0, places=12)
        # x is an isolated entity with no p mass -> stays exactly zero.
        self.assertEqual(rank2["x"], 0.0)

    def test_non_convergence_reported_with_final_iteration_count(self):
        data = {
            "name": "slow",
            "entities": ["a", "b"],
            "passages": {"pa": {"a": 1}, "pb": {"b": 1}},
            "triples": [["a", "rel", "b", 1]],
            "query": {"seeds": {"a": 1}},
            "options": {"max_iter": 1, "tol": 1e-12},
        }
        report = retrieve(data)
        self.assertFalse(report["converged"])
        self.assertEqual(report["iterations"], 1)
        self.assertEqual(len(report["results"]), 2)

    def test_loose_tolerance_stops_after_first_iteration(self):
        data = base_fixture()
        data["options"] = {"tol": 100.0}
        report = retrieve(data)
        self.assertTrue(report["converged"])
        self.assertEqual(report["iterations"], 1)

    def test_ties_ordered_by_id_ascending(self):
        data = {
            "name": "tie",
            "entities": ["s", "a", "b"],
            "passages": {"d_a": {"a": 1}, "d_b": {"b": 1}},
            "triples": [["s", "rel", "a", 1], ["s", "rel", "b", 1]],
            "query": {"seeds": {"s": 1}},
            "options": {"damping": 0.5, "top_k": 2, "tol": 1e-12},
        }
        report = retrieve(data)
        docs = [(r["doc_id"], r["score"]) for r in report["results"]]
        self.assertEqual(docs[0][0], "d_a")
        self.assertEqual(docs[1][0], "d_b")
        self.assertEqual(docs[0][1], docs[1][1])


class ValidationErrorCodeTests(unittest.TestCase):
    def test_missing_required_top_level_fields(self):
        for removed in ("name", "entities", "passages", "query"):
            def mutate(data, key=removed):
                del data[key]
            expect_error_code(self, "INVALID_FIXTURE", mutate)

    def test_unknown_top_level_field_rejected(self):
        expect_error_code(self, "INVALID_FIXTURE",
                          lambda d: d.update({"unexpected": 1}))

    def test_wrong_top_level_types(self):
        expect_error_code(self, "INVALID_FIXTURE", lambda d: d.update(entities="a,b"))
        expect_error_code(self, "INVALID_FIXTURE", lambda d: d.update(passages=[]))
        expect_error_code(self, "INVALID_FIXTURE", lambda d: d.update(query=[]))
        expect_error_code(self, "INVALID_FIXTURE", lambda d: d.update(name=123))
        expect_error_code(self, "INVALID_FIXTURE", lambda d: d.update(triples={}))
        expect_error_code(self, "INVALID_FIXTURE", lambda d: d.update(synonyms={}))

    def test_options_must_be_object_with_known_keys(self):
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options=[]))
        expect_error_code(self, "INVALID_OPTION",
                          lambda d: d.update(options={"unknown_opt": 1}))

    def test_damping_domain_and_type(self):
        for bad in (0, 1, -0.2, 1.5):
            expect_error_code(self, "INVALID_DAMPING",
                              lambda d, v=bad: d.update(options={"damping": v}))
        expect_error_code(self, "INVALID_OPTION",
                          lambda d: d.update(options={"damping": "0.5"}))
        expect_error_code(self, "INVALID_OPTION",
                          lambda d: d.update(options={"damping": True}))
        # Boundary-valid values are accepted.
        for good in (0.0001, 0.9999):
            data = base_fixture()
            data["options"] = {"damping": good}
            self.assertIsNone(retrieve(data)["error"])

    def test_other_option_domains(self):
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"tol": -1}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"tol": "1e-9"}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"max_iter": 0}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"max_iter": 1.5}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"top_k": 0}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"top_k": "3"}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"passage_weight_factor": 1.2}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"passage_weight_factor": -0.1}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"synonym_threshold": 1.1}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"directed": "false"}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"exclude_docs": "p1"}))
        expect_error_code(self, "INVALID_OPTION", lambda d: d.update(options={"exclude_docs": [1]}))

    def test_negative_weights_map_to_NEGATIVE_WEIGHT(self):
        expect_error_code(self, "NEGATIVE_WEIGHT",
                          lambda d: d["triples"].append(["a", "r", "b", -1]))
        expect_error_code(self, "NEGATIVE_WEIGHT",
                          lambda d: d["passages"]["p1"].update({"a": -1}))
        expect_error_code(self, "NEGATIVE_WEIGHT",
                          lambda d: d["query"]["seeds"].update({"a": -2}))
        expect_error_code(self, "NEGATIVE_WEIGHT",
                          lambda d: d["synonyms"].append(["a", "b", -0.1]))
        expect_error_code(self, "NEGATIVE_WEIGHT",
                          lambda d: d["query"]["priors"].update({"p1": -1}))

    def test_non_numeric_weights_are_invalid_fixture(self):
        expect_error_code(self, "INVALID_FIXTURE",
                          lambda d: d["triples"].append(["a", "r", "b", "heavy"]))
        expect_error_code(self, "INVALID_FIXTURE",
                          lambda d: d["passages"]["p1"].update({"a": "two"}))
        expect_error_code(self, "INVALID_FIXTURE",
                          lambda d: d["query"]["seeds"].update({"a": float("nan")}))

    def test_unknown_nodes_map_to_UNKNOWN_NODE(self):
        expect_error_code(self, "UNKNOWN_NODE",
                          lambda d: d["triples"].append(["ghost", "r", "b"]))
        expect_error_code(self, "UNKNOWN_NODE",
                          lambda d: d["triples"].append(["a", "r", "ghost"]))
        expect_error_code(self, "UNKNOWN_NODE",
                          lambda d: d["synonyms"].append(["a", "ghost", 0.9]))
        expect_error_code(self, "UNKNOWN_NODE",
                          lambda d: d["query"]["seeds"].update({"ghost": 1}))
        expect_error_code(self, "UNKNOWN_NODE",
                          lambda d: d["query"]["priors"].update({"ghost_doc": 1}))
        # A mention key that is not a declared entity is an unknown node too.
        expect_error_code(self, "UNKNOWN_NODE",
                          lambda d: d["passages"]["p1"].update({"undeclared": 1}))

    def test_duplicate_nodes_map_to_DUPLICATE_NODE(self):
        expect_error_code(self, "DUPLICATE_NODE",
                          lambda d: d.update(entities=["a", "b", "a", "c"]))
        expect_error_code(self, "DUPLICATE_NODE",
                          lambda d: d.update(entities=["a", "p1", "b"]))

    def test_empty_seeds_map_to_EMPTY_SEEDS(self):
        expect_error_code(self, "EMPTY_SEEDS", lambda d: d["query"].update(seeds={}))
        expect_error_code(self, "EMPTY_SEEDS",
                          lambda d: d["query"].update(seeds={"a": 0, "b": 0}))

    def test_missing_seeds_object_is_invalid_fixture(self):
        def mutate(d):
            del d["query"]["seeds"]
        expect_error_code(self, "INVALID_FIXTURE", mutate)

    def test_excluded_prior_doc_is_not_unknown(self):
        # The strict fixture relies on a prior on an excluded doc being ignored.
        data = base_fixture()
        data["options"] = {"exclude_docs": ["p2"]}
        data["query"]["priors"]["p2"] = 9
        report = retrieve(data)
        self.assertIsNone(report["error"])
        # 3 declared entities + only p1 survives (p2 is excluded).
        self.assertEqual(report["nodes"], 4)


class FileAndCliErrorTests(unittest.TestCase):
    def _write_fixture(self, payload):
        # Keep temp fixtures inside the workspace so the checker subprocess can
        # always read them, regardless of the system temp directory policy.
        tmpdir = tempfile.mkdtemp(prefix="hippoppr_test_", dir=str(ROOT))
        path = Path(tmpdir) / "bad.json"
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")
        self.addCleanup(shutil.rmtree, tmpdir, ignore_errors=True)
        return str(path)

    def test_missing_file_reports_invalid_fixture(self):
        report = run_file(str(Path(tempfile.gettempdir()) / "hippoppr_does_not_exist_12345.json"))
        self.assertEqual(report, {"error": "INVALID_FIXTURE"})

    def test_malformed_json_reports_invalid_fixture(self):
        path = self._write_fixture("{not json")
        self.assertEqual(run_file(path), {"error": "INVALID_FIXTURE"})

    def test_top_level_array_reports_invalid_fixture(self):
        path = self._write_fixture([1, 2, 3])
        self.assertEqual(run_file(path), {"error": "INVALID_FIXTURE"})

    def test_error_codes_round_trip_through_cli(self):
        cases = [
            ({"name": "x"}, "INVALID_FIXTURE"),
            ({"name": "x", "entities": ["a"], "passages": {}, "query": {"seeds": {"a": 1}},
              "options": {"damping": 2}}, "INVALID_DAMPING"),
            ({"name": "x", "entities": ["a"], "passages": {}, "query": {"seeds": {}}},
             "EMPTY_SEEDS"),
            ({"name": "x", "entities": ["a"], "passages": {},
              "triples": [["a", "r", "ghost"]], "query": {"seeds": {"a": 1}}},
             "UNKNOWN_NODE"),
            ({"name": "x", "entities": ["a", "b"], "passages": {},
              "triples": [["a", "r", "b", -1]], "query": {"seeds": {"a": 1}}},
             "NEGATIVE_WEIGHT"),
            ({"name": "x", "entities": ["a", "a"], "passages": {},
              "query": {"seeds": {"a": 1}}}, "DUPLICATE_NODE"),
            ({"name": "x", "entities": ["a"], "passages": {},
              "query": {"seeds": {"a": 1}}, "options": {"top_k": 0}},
             "INVALID_OPTION"),
        ]
        for payload, code in cases:
            with self.subTest(code=code):
                path = self._write_fixture(payload)
                proc = subprocess.run(
                    [sys.executable, "-B", str(CHECKER), path],
                    capture_output=True, text=True)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(json.loads(proc.stdout), {"error": code})


if __name__ == "__main__":
    unittest.main()
