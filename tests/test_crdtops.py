import copy
import itertools
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from crdtops import CRDTCluster, run_scenario
from crdtops.cluster import join_states, query_state, _fresh_state

ROOT = Path(__file__).resolve().parent.parent


class BasicCRDTTests(unittest.TestCase):
    def test_pn_counter_basic(self):
        ops = [
            {"op": "inc", "replica": "r1", "delta": 4},
            {"op": "dec", "replica": "r1", "delta": 1},
            {"op": "query", "replica": "r1"},
        ]
        res = run_scenario("pn_counter", ["r1", "r2"], "add", ops)
        self.assertEqual(res[2]["value"], 3)

    def test_unknown_replica_error(self):
        res = run_scenario("pn_counter", ["r1"], "add", [{"op": "query", "replica": "ghost"}])
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["error_code"], "UNKNOWN_REPLICA")


# ---------------------------------------------------------------------------
# PN-Counter
# ---------------------------------------------------------------------------


class PNCounterTests(unittest.TestCase):
    def test_per_replica_pn_vectors(self):
        cluster = CRDTCluster("pn_counter", ["r1", "r2"])
        cluster.apply({"op": "inc", "replica": "r1", "delta": 5})
        cluster.apply({"op": "inc", "replica": "r1", "delta": 2})
        cluster.apply({"op": "dec", "replica": "r2", "delta": 3})
        self.assertEqual(cluster.states["r1"]["p"], {"r1": 7})
        self.assertEqual(cluster.states["r2"]["n"], {"r2": 3})
        self.assertEqual(cluster.states["r1"]["n"], {})

    def test_repeated_merge_is_idempotent(self):
        """Duplicate delivery of the same state must not double count."""
        ops = [
            {"op": "inc", "replica": "r1", "delta": 10},
            {"op": "dec", "replica": "r2", "delta": 4},
            {"op": "merge", "src": "r2", "dst": "r1"},
            {"op": "query", "replica": "r1"},
            {"op": "merge", "src": "r2", "dst": "r1"},
            {"op": "merge", "src": "r2", "dst": "r1"},
            {"op": "query", "replica": "r1"},
        ]
        res = run_scenario("pn_counter", ["r1", "r2"], "add", ops)
        self.assertEqual(res[3]["value"], 6)
        self.assertEqual(res[6]["value"], 6)

    def test_out_of_order_merges_converge(self):
        """Merge direction / ordering must converge to the same value."""
        def build_and_merge(forward):
            cluster = CRDTCluster("pn_counter", ["r1", "r2"])
            cluster.apply({"op": "inc", "replica": "r1", "delta": 8})
            cluster.apply({"op": "dec", "replica": "r2", "delta": 5})
            cluster.apply({"op": "inc", "replica": "r2", "delta": 2})
            if forward:
                cluster.apply({"op": "merge", "src": "r2", "dst": "r1"})
                return cluster.states["r1"]
            cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
            return cluster.states["r2"]

        self.assertEqual(build_and_merge(True), build_and_merge(False))
        self.assertEqual(query_state("pn_counter", build_and_merge(True)), 5)

    def test_merge_uses_componentwise_max_not_sum(self):
        cluster = CRDTCluster("pn_counter", ["r1", "r2"])
        cluster.apply({"op": "inc", "replica": "r1", "delta": 5})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        cluster.apply({"op": "inc", "replica": "r1", "delta": 2})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        # r2 must hold max(r1.p=7, r2.p=5) = 7 rather than 5 + 7.
        self.assertEqual(cluster.states["r2"]["p"], {"r1": 7})
        self.assertEqual(cluster.apply({"op": "query", "replica": "r2"})["value"], 7)

    def test_merge_does_not_mutate_source(self):
        cluster = CRDTCluster("pn_counter", ["r1", "r2"])
        cluster.apply({"op": "inc", "replica": "r1", "delta": 9})
        before = copy.deepcopy(cluster.states["r2"])
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        self.assertEqual(cluster.states["r1"], {"p": {"r1": 9}, "n": {}})
        self.assertNotEqual(before, cluster.states["r2"])

    def test_self_merge_is_safe(self):
        cluster = CRDTCluster("pn_counter", ["r1"])
        cluster.apply({"op": "inc", "replica": "r1", "delta": 3})
        res = cluster.apply({"op": "merge", "src": "r1", "dst": "r1"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["value"], 3)

    def test_counter_rejects_set_operations(self):
        res = run_scenario("pn_counter", ["r1"], "add", [
            {"op": "add", "replica": "r1", "element": "x"},
        ])
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["error_code"], "UNSUPPORTED_OP")

    def test_unknown_replica_on_inc_and_merge(self):
        cluster = CRDTCluster("pn_counter", ["r1"])
        r1 = cluster.apply({"op": "inc", "replica": "ghost", "delta": 1})
        r2 = cluster.apply({"op": "merge", "src": "ghost", "dst": "r1"})
        self.assertEqual(r1["error_code"], "UNKNOWN_REPLICA")
        self.assertEqual(r2["error_code"], "UNKNOWN_REPLICA")
        self.assertEqual(r2["replica"], "r1")

    def test_verify_laws_three_replicas(self):
        ops = [
            {"op": "inc", "replica": "r1", "delta": 6},
            {"op": "dec", "replica": "r2", "delta": 2},
            {"op": "inc", "replica": "r3", "delta": 4},
            {"op": "dec", "replica": "r3", "delta": 1},
            {"op": "verify_laws", "replicas": ["r1", "r2", "r3"]},
        ]
        res = run_scenario("pn_counter", ["r1", "r2", "r3"], "add", ops)
        laws = res[-1]
        self.assertTrue(laws["ok"])
        self.assertTrue(laws["idempotent"])
        self.assertTrue(laws["commutative"])
        self.assertTrue(laws["associative"])
        self.assertEqual(laws["merged_value"], 7)

    def test_verify_laws_two_replicas_associative_is_none(self):
        res = run_scenario("pn_counter", ["r1", "r2"], "add", [
            {"op": "inc", "replica": "r1", "delta": 1},
            {"op": "verify_laws", "replicas": ["r1", "r2"]},
        ])
        laws = res[-1]
        self.assertTrue(laws["ok"])
        self.assertIsNone(laws["associative"])
        self.assertEqual(laws["merged_value"], 1)

    def test_verify_laws_does_not_pollute_replicas(self):
        cluster = CRDTCluster("pn_counter", ["r1", "r2", "r3"])
        cluster.apply({"op": "inc", "replica": "r1", "delta": 6})
        cluster.apply({"op": "dec", "replica": "r2", "delta": 2})
        snapshot = copy.deepcopy(cluster.states)
        out = cluster.apply({"op": "verify_laws", "replicas": ["r1", "r2", "r3"]})
        self.assertTrue(out["ok"])
        self.assertEqual(cluster.states, snapshot)

    def test_verify_laws_unknown_replica(self):
        res = run_scenario("pn_counter", ["r1", "r2"], "add", [
            {"op": "verify_laws", "replicas": ["r1", "ghost"]},
        ])
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["error_code"], "UNKNOWN_REPLICA")
        self.assertIsNone(res[0]["idempotent"])


# ---------------------------------------------------------------------------
# LWW-Element-Set
# ---------------------------------------------------------------------------


class LWWElementSetTests(unittest.TestCase):
    def test_newer_remove_wins_older_remove_loses(self):
        ops = [
            {"op": "add", "replica": "r1", "element": "x", "ts": 1},
            {"op": "remove", "replica": "r1", "element": "x", "ts": 2},
            {"op": "query", "replica": "r1"},
            {"op": "remove", "replica": "r1", "element": "x", "ts": 0},
            {"op": "query", "replica": "r1"},
        ]
        res = run_scenario("lww_set", ["r1"], "add", ops)
        self.assertEqual(res[2]["value"], [])
        # An out-of-order, older remove must not resurrect the element.
        self.assertEqual(res[4]["value"], [])
        # The full tombstone record is retained.
        self.assertEqual(res[4]["ok"], True)

    def test_re_add_with_newer_timestamp_returns_element(self):
        res = run_scenario("lww_set", ["r1"], "add", [
            {"op": "add", "replica": "r1", "element": "x", "ts": 1},
            {"op": "remove", "replica": "r1", "element": "x", "ts": 2},
            {"op": "add", "replica": "r1", "element": "x", "ts": 3},
            {"op": "query", "replica": "r1"},
        ])
        self.assertEqual(res[-1]["value"], ["x"])

    def test_exact_tie_bias_add_vs_remove(self):
        # Exact equal composite keys require the same replica and timestamp.
        add_bias = run_scenario("lww_set", ["r1"], "add", [
            {"op": "add", "replica": "r1", "element": "x", "ts": 5},
            {"op": "remove", "replica": "r1", "element": "x", "ts": 5},
            {"op": "query", "replica": "r1"},
        ])
        rem_bias = run_scenario("lww_set", ["r1"], "remove", [
            {"op": "add", "replica": "r1", "element": "x", "ts": 5},
            {"op": "remove", "replica": "r1", "element": "x", "ts": 5},
            {"op": "query", "replica": "r1"},
        ])
        self.assertEqual(add_bias[-1]["value"], ["x"])
        self.assertEqual(rem_bias[-1]["value"], [])

    def test_replica_id_breaks_timestamp_tie(self):
        """Composite key (ts, replica_id) ordering decides concurrent writes."""
        cluster = CRDTCluster("lww_set", ["r1", "r2"], lww_bias="remove")
        cluster.apply({"op": "add", "replica": "r2", "element": "x", "ts": 5})
        cluster.apply({"op": "remove", "replica": "r1", "element": "x", "ts": 5})
        cluster.apply({"op": "merge", "src": "r2", "dst": "r1"})
        # r2's add key (5, r2) > r1's rem key (5, r1): add wins even under
        # remove bias because the bias only applies to an exact key tie.
        self.assertEqual(cluster.apply({"op": "query", "replica": "r1"})["value"], ["x"])

        # Reverse ordering: the larger replica id carries the remove; add bias
        # cannot rescue the element because the composite keys are not tied.
        other = CRDTCluster("lww_set", ["r1", "r2"], lww_bias="add")
        other.apply({"op": "add", "replica": "r1", "element": "y", "ts": 5})
        other.apply({"op": "remove", "replica": "r2", "element": "y", "ts": 5})
        other.apply({"op": "merge", "src": "r2", "dst": "r1"})
        self.assertEqual(other.apply({"op": "query", "replica": "r1"})["value"], [])

    def test_out_of_order_delivery_across_replicas(self):
        cluster = CRDTCluster("lww_set", ["r1", "r2"])
        # r2 receives a remove before the add; later the older add arrives.
        cluster.apply({"op": "remove", "replica": "r2", "element": "x", "ts": 10})
        cluster.apply({"op": "add", "replica": "r1", "element": "x", "ts": 5})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        self.assertEqual(cluster.apply({"op": "query", "replica": "r2"})["value"], [])

    def test_merge_takes_per_element_max_keys(self):
        cluster = CRDTCluster("lww_set", ["r1", "r2"], lww_bias="add")
        cluster.apply({"op": "add", "replica": "r1", "element": "a", "ts": 3})
        cluster.apply({"op": "add", "replica": "r2", "element": "a", "ts": 1})
        cluster.apply({"op": "remove", "replica": "r2", "element": "a", "ts": 2})
        cluster.apply({"op": "add", "replica": "r2", "element": "b", "ts": 7})
        cluster.apply({"op": "merge", "src": "r2", "dst": "r1"})
        state = cluster.states["r1"]
        self.assertEqual(state["add_set"], {"a": (3, "r1"), "b": (7, "r2")})
        self.assertEqual(state["rem_set"], {"a": (2, "r2")})
        self.assertEqual(cluster.apply({"op": "query", "replica": "r1"})["value"], ["a", "b"])
        # Repeated merge is idempotent and leaves tombstones intact.
        cluster.apply({"op": "merge", "src": "r2", "dst": "r1"})
        self.assertEqual(state["rem_set"], {"a": (2, "r2")})

    def test_query_sorted_strings(self):
        res = run_scenario("lww_set", ["r1"], "add", [
            {"op": "add", "replica": "r1", "element": "z", "ts": 1},
            {"op": "add", "replica": "r1", "element": "a", "ts": 1},
            {"op": "add", "replica": "r1", "element": "m", "ts": 1},
            {"op": "query", "replica": "r1"},
        ])
        self.assertEqual(res[-1]["value"], ["a", "m", "z"])

    def test_missing_timestamp_is_invalid_op(self):
        res = run_scenario("lww_set", ["r1"], "add", [
            {"op": "add", "replica": "r1", "element": "x"},
        ])
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["error_code"], "INVALID_OP")

    def test_lww_rejects_counter_style_and_unknown(self):
        cluster = CRDTCluster("lww_set", ["r1"])
        bad = cluster.apply({"op": "inc", "replica": "r1", "delta": 1})
        ghost = cluster.apply({"op": "add", "replica": "nope", "element": "x", "ts": 1})
        self.assertEqual(bad["error_code"], "UNSUPPORTED_OP")
        self.assertEqual(ghost["error_code"], "UNKNOWN_REPLICA")

    def test_verify_laws_under_both_biases(self):
        for bias in ("add", "remove"):
            res = run_scenario("lww_set", ["r1", "r2", "r3"], bias, [
                {"op": "add", "replica": "r1", "element": "x", "ts": 1},
                {"op": "remove", "replica": "r2", "element": "x", "ts": 2},
                {"op": "add", "replica": "r3", "element": "y", "ts": 4},
                {"op": "verify_laws", "replicas": ["r1", "r2", "r3"]},
            ])
            laws = res[-1]
            self.assertTrue(laws["ok"], bias)
            self.assertTrue(laws["associative"])
            self.assertEqual(laws["merged_value"], ["y"])


# ---------------------------------------------------------------------------
# OR-Set (Add-Wins / Observed-Remove)
# ---------------------------------------------------------------------------


class ORSetTests(unittest.TestCase):
    def test_unique_causal_tags_and_seq_monotonicity(self):
        cluster = CRDTCluster("or_set", ["r1", "r2"])
        cluster.apply({"op": "add", "replica": "r1", "element": "x"})
        cluster.apply({"op": "add", "replica": "r1", "element": "x"})
        cluster.apply({"op": "add", "replica": "r2", "element": "x"})
        tags = cluster.states["r1"]["elements"]["x"] | cluster.states["r2"]["elements"]["x"]
        self.assertEqual(tags, {"r1:1", "r1:2", "r2:1"})
        self.assertEqual(cluster.states["r1"]["seq"], 2)

    def test_observed_remove_only_tombstones_local_tags(self):
        cluster = CRDTCluster("or_set", ["r1", "r2"])
        cluster.apply({"op": "add", "replica": "r1", "element": "x"})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        cluster.apply({"op": "remove", "replica": "r2", "element": "x"})
        self.assertEqual(cluster.states["r2"]["tombstones"], {"r1:1"})
        self.assertNotIn("x", cluster.states["r2"]["elements"])
        # r1 still shows its tag: a local remove never touches another replica.
        self.assertIn("x", cluster.states["r1"]["elements"])

    def test_add_wins_concurrent_add_survives_remove(self):
        """The strict fixture scenario in a focused form."""
        cluster = CRDTCluster("or_set", ["r1", "r2", "r3"])
        cluster.apply({"op": "add", "replica": "r1", "element": "apple"})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        cluster.apply({"op": "remove", "replica": "r2", "element": "apple"})
        cluster.apply({"op": "add", "replica": "r3", "element": "apple"})  # concurrent, unseen
        cluster.apply({"op": "merge", "src": "r2", "dst": "r1"})
        cluster.apply({"op": "merge", "src": "r3", "dst": "r1"})
        self.assertEqual(cluster.apply({"op": "query", "replica": "r1"})["value"], ["apple"])

    def test_duplicate_merge_delivery_is_idempotent(self):
        cluster = CRDTCluster("or_set", ["r1", "r2"])
        cluster.apply({"op": "add", "replica": "r1", "element": "x"})
        cluster.apply({"op": "add", "replica": "r2", "element": "y"})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        snapshot = copy.deepcopy(cluster.states["r2"])
        for _ in range(3):
            cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        self.assertEqual(cluster.states["r2"], snapshot)
        self.assertEqual(cluster.apply({"op": "query", "replica": "r2"})["value"], ["x", "y"])

    def test_remove_absent_element_is_noop(self):
        cluster = CRDTCluster("or_set", ["r1"])
        res = cluster.apply({"op": "remove", "replica": "r1", "element": "ghost"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["value"], [])
        self.assertEqual(cluster.states["r1"]["tombstones"], set())

    def test_readd_after_remove_uses_fresh_tag(self):
        cluster = CRDTCluster("or_set", ["r1"])
        cluster.apply({"op": "add", "replica": "r1", "element": "x"})
        cluster.apply({"op": "remove", "replica": "r1", "element": "x"})
        cluster.apply({"op": "add", "replica": "r1", "element": "x"})
        self.assertEqual(cluster.states["r1"]["elements"]["x"], {"r1:2"})
        self.assertEqual(cluster.states["r1"]["tombstones"], {"r1:1"})
        self.assertEqual(cluster.apply({"op": "query", "replica": "r1"})["value"], ["x"])

    def test_tombstone_propagates_through_merge_chain(self):
        cluster = CRDTCluster("or_set", ["r1", "r2", "r3"])
        cluster.apply({"op": "add", "replica": "r1", "element": "x"})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r2"})
        cluster.apply({"op": "remove", "replica": "r2", "element": "x"})
        cluster.apply({"op": "merge", "src": "r2", "dst": "r3"})
        cluster.apply({"op": "merge", "src": "r1", "dst": "r3"})  # stale tagged add arrives late
        self.assertNotIn("x", cluster.states["r3"]["elements"])
        self.assertEqual(cluster.apply({"op": "query", "replica": "r3"})["value"], [])

    def test_verify_laws_diverged_three_replicas(self):
        cluster = CRDTCluster("or_set", ["r1", "r2", "r3"])
        cluster.apply({"op": "add", "replica": "r1", "element": "a"})
        cluster.apply({"op": "add", "replica": "r2", "element": "b"})
        cluster.apply({"op": "remove", "replica": "r2", "element": "b"})
        cluster.apply({"op": "add", "replica": "r3", "element": "c"})
        before = copy.deepcopy(cluster.states)
        laws = cluster.apply({"op": "verify_laws", "replicas": ["r1", "r2", "r3"]})
        self.assertTrue(laws["ok"])
        self.assertTrue(laws["idempotent"])
        self.assertTrue(laws["commutative"])
        self.assertTrue(laws["associative"])
        self.assertEqual(laws["merged_value"], ["a", "c"])
        self.assertEqual(cluster.states, before)  # no pollution

    def test_join_helpers_are_pure_on_source(self):
        a = _fresh_state("or_set")
        b = _fresh_state("or_set")
        a["elements"]["x"] = {"r1:1"}
        a["seq"] = 1
        b["tombstones"] = {"r1:1"}
        b_snapshot = copy.deepcopy(b)
        joined = join_states("or_set", copy.deepcopy(a), b)
        self.assertEqual(b, b_snapshot)
        self.assertEqual(joined["elements"], {})
        self.assertEqual(joined["tombstones"], {"r1:1"})

    def test_or_set_rejects_counter_ops_and_unknown(self):
        cluster = CRDTCluster("or_set", ["r1"])
        self.assertEqual(cluster.apply({"op": "inc", "replica": "r1", "delta": 1})["error_code"],
                         "UNSUPPORTED_OP")
        self.assertEqual(cluster.apply({"op": "query", "replica": "x"})["error_code"],
                         "UNKNOWN_REPLICA")

    def test_response_envelope_shape(self):
        res = run_scenario("or_set", ["r1"], "add", [
            {"op": "add", "replica": "r1", "element": "x"},
            {"op": "merge", "src": "r1", "dst": "r1"},
            {"op": "query", "replica": "r1"},
        ])
        self.assertEqual(set(res[0]), {"op", "ok", "error_code", "replica", "value"})
        self.assertEqual(set(res[2]), {"op", "ok", "error_code", "replica", "value"})
        laws = run_scenario("or_set", ["r1", "r2"], "add", [
            {"op": "verify_laws", "replicas": ["r1", "r2"]},
        ])[0]
        self.assertEqual(set(laws),
                         {"op", "ok", "error_code", "idempotent", "commutative",
                          "associative", "merged_value"})


# ---------------------------------------------------------------------------
# Randomized algebraic property checks (seeded, deterministic)
# ---------------------------------------------------------------------------


class AlgebraicLawPropertyTests(unittest.TestCase):
    REPLICAS = ["r1", "r2", "r3"]

    def _assert_laws(self, crdt_type, bias, ops):
        cluster = CRDTCluster(crdt_type, self.REPLICAS, lww_bias=bias)
        for op in ops:
            cluster.apply(op)
        states = {r: copy.deepcopy(cluster.states[r]) for r in self.REPLICAS}

        # Idempotency: join(s, s) == s for every replica state.
        for r in self.REPLICAS:
            joined = join_states(crdt_type, copy.deepcopy(states[r]), states[r], bias)
            self.assertEqual(joined, states[r])

        # Commutativity: every pairwise merge order converges.
        for x, y in itertools.permutations(self.REPLICAS, 2):
            xy = join_states(crdt_type, copy.deepcopy(states[x]), states[y], bias)
            yx = join_states(crdt_type, copy.deepcopy(states[y]), states[x], bias)
            self.assertEqual(xy, yx)
            self.assertEqual(query_state(crdt_type, xy, bias),
                             query_state(crdt_type, yx, bias))

        # Associativity + commutativity: all six permutation-based full joins
        # converge to the same least upper bound.
        reference = None
        for perm in itertools.permutations(self.REPLICAS):
            acc = copy.deepcopy(states[perm[0]])
            for nxt in perm[1:]:
                join_states(crdt_type, acc, states[nxt], bias)
            if reference is None:
                reference = acc
            else:
                self.assertEqual(acc, reference)

    def test_randomized_all_three_types(self):
        rng = random.Random(42)
        for _ in range(60):
            pn_ops = [
                {"op": rng.choice(["inc", "dec"]), "replica": rng.choice(self.REPLICAS),
                 "delta": rng.randint(1, 9)}
                for _ in range(rng.randint(1, 20))
            ]
            pn_ops += [{"op": "merge", "src": x, "dst": y}
                       for x, y in (rng.sample(self.REPLICAS, 2)
                                    for _ in range(rng.randint(0, 6)))]
            self._assert_laws("pn_counter", "add", pn_ops)

            for bias in ("add", "remove"):
                lww_ops = [
                    {"op": rng.choice(["add", "remove"]), "replica": rng.choice(self.REPLICAS),
                     "element": rng.choice(["a", "b", "c"]), "ts": rng.randint(0, 12)}
                    for _ in range(rng.randint(1, 25))
                ]
                lww_ops += [{"op": "merge", "src": x, "dst": y}
                            for x, y in (rng.sample(self.REPLICAS, 2)
                                         for _ in range(rng.randint(0, 6)))]
                self._assert_laws("lww_set", bias, lww_ops)

            or_ops = [
                {"op": rng.choice(["add", "remove"]), "replica": rng.choice(self.REPLICAS),
                 "element": rng.choice(["a", "b", "c"])}
                for _ in range(rng.randint(1, 25))
            ]
            or_ops += [{"op": "merge", "src": x, "dst": y}
                       for x, y in (rng.sample(self.REPLICAS, 2)
                                    for _ in range(rng.randint(0, 8)))]
            self._assert_laws("or_set", "add", or_ops)


# ---------------------------------------------------------------------------
# CLI contract
# ---------------------------------------------------------------------------


class CLIContractTests(unittest.TestCase):
    def _run_cli(self, *paths):
        env = dict(os.environ)
        env["TMPDIR"] = tempfile.gettempdir()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "crdtops_check.py"), *paths],
            cwd=ROOT, env=env, capture_output=True, text=True,
        )

    def test_no_arguments_exit_code_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr)

    def test_fixtures_exit_zero_and_valid(self):
        proc = self._run_cli(str(ROOT / "fixtures/basic_crdtops.json"),
                             str(ROOT / "fixtures/strict_crdtops.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_crdtops", "strict_crdtops"])
        self.assertTrue(all(r["valid"] for r in reports))
        strict = reports[1]
        verify = next(r for r in strict["results"] if r["op"] == "verify_laws")
        self.assertTrue(verify["associative"])
        self.assertEqual(strict["results"][-1]["value"], ["apple", "banana"])

    def test_invalid_schema_reports_false_exit_one(self):
        bad = ROOT / "fixtures" / "_tmp_bad.json"
        try:
            bad.write_text(json.dumps({"name": "bad", "crdt_type": "nope",
                                       "replicas": ["r1"], "operations": []}),
                           encoding="utf-8")
            proc = self._run_cli(str(bad))
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)[0]
            self.assertFalse(report["valid"])
            self.assertEqual(report["results"], [])
        finally:
            bad.unlink(missing_ok=True)

    def test_unreadable_file_exit_one(self):
        proc = self._run_cli(str(ROOT / "fixtures" / "does_not_exist.json"))
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)[0]
        self.assertFalse(report["valid"])


if __name__ == "__main__":
    unittest.main()
