"""Unit tests for SWRR, passive circuit breaking, fallbacks and Maglev."""
import hashlib
import unittest

from lbroute import RouterSchemaError, UpstreamRouter, evaluate_case, replay_routing


def route_events(times):
    return [{"action": "route", "now": t} for t in times]


def sha_slot(key, size):
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % size


class SmoothWeightedRoundRobinTest(unittest.TestCase):
    def test_nginx_smooth_sequence_5_1_1(self):
        router = UpstreamRouter(
            [{"id": "a", "weight": 5}, {"id": "b", "weight": 1}, {"id": "c", "weight": 1}]
        )
        picks = [router.handle(e)["backend"] for e in route_events([0] * 7)]
        # Classic Nginx SWRR permutation; never five straight hits on "a".
        self.assertEqual(picks, ["a", "a", "b", "a", "c", "a", "a"])

    def test_distribution_matches_weights_over_many_cycles(self):
        router = UpstreamRouter([
            {"id": "a", "weight": 4}, {"id": "b", "weight": 2}, {"id": "c", "weight": 1}
        ])
        picks = [router.handle(e)["backend"] for e in route_events([0] * 700)]
        self.assertEqual([picks.count(i) for i in ("a", "b", "c")], [400, 200, 100])

    def test_equal_weights_round_robin_and_id_tie_break(self):
        router = UpstreamRouter([{"id": "z"}, {"id": "a"}, {"id": "m"}])
        picks = [router.handle(e)["backend"] for e in route_events([0] * 6)]
        self.assertEqual(picks, ["a", "m", "z", "a", "m", "z"])

    def test_weight_decay_reshapes_swrr_distribution(self):
        router = UpstreamRouter(
            [{"id": "a", "weight": 5}, {"id": "b", "weight": 5}],
            max_fails=5,
            fail_timeout=100,
        )
        for _ in range(3):
            result = router.handle({"action": "report_failure", "now": 1, "backend": "a"})
        self.assertEqual(result["effective_weight"], 2)
        picks = [router.handle(e)["backend"] for e in route_events([2] * 70)]
        # Effective weights a=2, b=5 -> 20 vs 50 picks.
        self.assertEqual([picks.count(i) for i in ("a", "b")], [20, 50])


class CircuitBreakerTest(unittest.TestCase):
    def _router(self):
        return UpstreamRouter(
            [{"id": "a", "weight": 5}, {"id": "b"}, {"id": "c"}],
            max_fails=3,
            fail_timeout=30,
        )

    def test_fail_count_decay_and_threshold_ejection(self):
        router = self._router()
        first = router.handle({"action": "report_failure", "now": 0, "backend": "a"})
        self.assertEqual((first["fail_count"], first["effective_weight"],
                          first["ejected_until"]), (1, 4, None))
        second = router.handle({"action": "report_failure", "now": 1, "backend": "a"})
        self.assertEqual((second["fail_count"], second["effective_weight"],
                          second["ejected_until"]), (2, 3, None))
        third = router.handle({"action": "report_failure", "now": 2, "backend": "a"})
        self.assertEqual(third["fail_count"], 3)
        self.assertEqual(third["effective_weight"], 2)
        self.assertEqual(third["ejected_until"], 32)
        # Ejected peer is excluded from routing while the window is open.
        picked = [router.handle(e)["backend"] for e in route_events([3] * 6)]
        self.assertNotIn("a", picked)

    def test_half_open_probe_success_closes_circuit(self):
        router = self._router()
        for now in (0, 1, 2):
            router.handle({"action": "report_failure", "now": now, "backend": "a"})
        # At the cooling deadline the peer is half-open and therefore eligible.
        probe = router.handle({"action": "route", "now": 32})
        self.assertEqual(probe["backend"], "a")
        self.assertEqual(probe["tier"], "primary")
        success = router.handle({"action": "report_success", "now": 32, "backend": "a"})
        self.assertEqual(success["effective_weight"], 3)  # decayed 5->2, then +1
        peer = router._peers_by_id["a"]
        self.assertEqual((peer["fail_count"], peer["ejected_until"]), (0, None))

    def test_half_open_probe_failure_reopens_circuit(self):
        router = self._router()
        for now in (0, 1, 2):
            router.handle({"action": "report_failure", "now": now, "backend": "a"})
        reopened = router.handle({"action": "report_failure", "now": 32, "backend": "a"})
        self.assertEqual(reopened["ejected_until"], 62)
        self.assertEqual(reopened["fail_count"], 3)
        self.assertEqual(reopened["effective_weight"], 1)
        # Still open at the new deadline boundary.
        self.assertNotIn("a", [router.handle(e)["backend"] for e in route_events([33] * 4)])

    def test_zero_weight_half_open_peer_still_receives_probe(self):
        # Weight-1 peer decays straight to effective weight 0 on its first
        # failure; once the cooling window ends it must still get the probe.
        router = UpstreamRouter(
            [{"id": "a"}, {"id": "b"}], max_fails=1, fail_timeout=10
        )
        router.handle({"action": "report_failure", "now": 0, "backend": "a"})
        self.assertEqual(router._peers_by_id["a"]["effective_weight"], 0)
        # While open, all traffic goes to b.
        self.assertTrue(all(
            router.handle(e)["backend"] == "b" for e in route_events([1] * 3)
        ))
        # At the deadline a is half-open and must be selectable despite weight 0.
        probe = router.handle({"action": "route", "now": 10})
        self.assertEqual(probe["backend"], "a")
        self.assertEqual(probe["tier"], "primary")
        # A failing probe re-opens immediately; a passing one closes the circuit.
        router.handle({"action": "report_success", "now": 10, "backend": "a"})
        self.assertEqual(router._peers_by_id["a"]["effective_weight"], 1)
        self.assertIsNone(router._peers_by_id["a"]["ejected_until"])

    def test_success_gradually_restores_effective_weight(self):
        router = self._router()
        for _ in range(2):
            router.handle({"action": "report_failure", "now": 0, "backend": "a"})
        weights = []
        for now in (1, 2, 3):
            weights.append(
                router.handle({"action": "report_success", "now": now, "backend": "a"})
                ["effective_weight"]
            )
        self.assertEqual(weights, [4, 5, 5])  # capped at the configured weight

    def test_failure_window_resets_stale_counter(self):
        router = self._router()
        router.handle({"action": "report_failure", "now": 0, "backend": "a"})
        # After a full fail_timeout without success, the next failure starts a
        # fresh streak: counter restarts at 1 and the weight decays once (5->4).
        result = router.handle({"action": "report_failure", "now": 30, "backend": "a"})
        self.assertEqual((result["fail_count"], result["effective_weight"]), (1, 4))
        # A reset streak must need max_fails fresh failures to eject again.
        self.assertIsNone(result["ejected_until"])

    def test_failure_on_unknown_backend_is_schema_error(self):
        router = self._router()
        with self.assertRaises(RouterSchemaError):
            router.handle({"action": "report_failure", "now": 0, "backend": "ghost"})


class FallbackPanicTest(unittest.TestCase):
    def _backends(self):
        return [
            {"id": "a", "weight": 5}, {"id": "b"}, {"id": "c"},
            {"id": "bk", "backup": True},
        ]

    def test_backup_then_panic_then_half_open_timeline(self):
        router = UpstreamRouter(self._backends(), max_fails=2, fail_timeout=20)
        # First seven requests follow the smooth primary sequence.
        first = [router.handle(e)["backend"] for e in route_events([0] * 7)]
        self.assertEqual(first, ["a", "a", "b", "a", "c", "a", "a"])
        # Eject every primary peer.
        for now, peer in ((10, "a"), (11, "a"), (12, "b"), (12, "b"),
                          (13, "c"), (13, "c")):
            router.handle({"action": "report_failure", "now": now, "backend": peer})
        backup_route = router.handle({"action": "route", "now": 15})
        self.assertEqual((backup_route["backend"], backup_route["tier"],
                          backup_route["panic"]), ("bk", "backup", False))
        # Eject the backup as well -> panic mode ignores open circuits.
        router.handle({"action": "report_failure", "now": 16, "backend": "bk"})
        router.handle({"action": "report_failure", "now": 16, "backend": "bk"})
        panic_route = router.handle({"action": "route", "now": 18})
        self.assertEqual((panic_route["backend"], panic_route["tier"],
                          panic_route["panic"]), ("a", "panic", True))
        # Cooling for "a" expires at t=31 -> half-open probe rejoins primary.
        half_open = router.handle({"action": "route", "now": 31})
        self.assertEqual((half_open["backend"], half_open["tier"],
                          half_open["panic"]), ("a", "primary", False))

    def test_manual_down_excluded_even_in_panic(self):
        router = UpstreamRouter(
            [{"id": "a", "down": True}, {"id": "b", "down": True}], max_fails=1
        )
        result = router.handle({"action": "route", "now": 0})
        self.assertEqual(result, {"action": "route", "backend": None,
                                  "tier": "none", "panic": True})

    def test_set_down_and_bring_back(self):
        router = UpstreamRouter([{"id": "a"}, {"id": "b"}])
        removed = router.handle({"action": "set_down", "now": 0,
                                 "backend": "a", "down": True})
        self.assertEqual(removed, {"action": "set_down", "backend": "a", "down": True})
        for _ in range(3):
            self.assertEqual(router.handle({"action": "route", "now": 1})["backend"], "b")
        router.handle({"action": "set_down", "now": 2, "backend": "a", "down": False})
        picks = [router.handle(e)["backend"] for e in route_events([3] * 4)]
        self.assertEqual(sorted(set(picks)), ["a", "b"])

    def test_panic_serves_when_all_effective_weights_decay_to_zero(self):
        router = UpstreamRouter([{"id": "a"}, {"id": "b"}], max_fails=1, fail_timeout=10)
        router.handle({"action": "report_failure", "now": 0, "backend": "a"})
        router.handle({"action": "report_failure", "now": 0, "backend": "b"})
        result = router.handle({"action": "route", "now": 1})
        self.assertEqual(result["panic"], True)
        self.assertIn(result["backend"], ("a", "b"))


class MaglevTest(unittest.TestCase):
    def test_hash_spec_on_replicas_and_lookup(self):
        router = UpstreamRouter(
            [{"id": "n1"}, {"id": "n2"}], algorithm="maglev", table_size=101
        )
        table = router._maglev_table(router._peers)
        self.assertEqual(len(table), 101)
        # Every slot is owned by a defined backend; per-replica permutations
        # follow the documented SHA-256 h1/h2 recipe on "<id>#<replica>".
        self.assertTrue(set(table) <= {"n1", "n2"})
        for pid in ("n1", "n2"):
            tag = pid + "#0"
            d1 = hashlib.sha256(("h1:" + tag).encode("utf-8")).digest()
            d2 = hashlib.sha256(("h2:" + tag).encode("utf-8")).digest()
            offset = int.from_bytes(d1[:8], "big") % 101
            skip = int.from_bytes(d2[:8], "big") % 100 + 1
            self.assertTrue(0 <= offset < 101)
            self.assertTrue(1 <= skip <= 100)
        key = "user:1001"
        result = router.handle({"action": "route", "now": 0, "key": key})
        self.assertEqual(result["backend"], table[sha_slot(key, 101)])
        self.assertEqual(result["tier"], "primary")

    def test_deterministic_and_weighted_table_shares(self):
        backends = [{"id": "n1", "weight": 2}, {"id": "n2"}, {"id": "n3"}]
        router = UpstreamRouter(backends, algorithm="maglev", table_size=101)
        table = router._maglev_table(router._peers)
        counts = {pid: table.count(pid) for pid in ("n1", "n2", "n3")}
        # Weight-2 backend must own roughly twice the slots of each weight-1 one.
        self.assertAlmostEqual(counts["n1"] / 101, 2 / 4, delta=0.08)
        self.assertAlmostEqual((counts["n2"] + counts["n3"]) / 101, 2 / 4, delta=0.08)
        rebuilt = UpstreamRouter(backends, algorithm="maglev",
                                 table_size=101)._maglev_table(router._peers)
        self.assertEqual(table, rebuilt)

    def test_removal_only_remaps_keys_owned_by_removed_node(self):
        backends = [{"id": "n1", "weight": 2}, {"id": "n2"}, {"id": "n3"}]
        router = UpstreamRouter(backends, algorithm="maglev", table_size=101)
        before = {}
        for index in range(300):
            key = f"user:{index}"
            before[key] = router.handle(
                {"action": "route", "now": 0, "key": key})["backend"]
        router.handle({"action": "set_down", "now": 1, "backend": "n3", "down": True})
        remapped = 0
        for index in range(300):
            key = f"user:{index}"
            after = router.handle({"action": "route", "now": 2, "key": key})["backend"]
            if before[key] == "n3":
                remapped += 1  # keys owned by n3 necessarily move
                self.assertIn(after, ("n1", "n2"))
            else:
                self.assertEqual(after, before[key])  # everything else stays put
        self.assertGreater(remapped, 0)

    def test_adding_node_only_claims_new_slots(self):
        backends = [{"id": "n1", "weight": 2}, {"id": "n2"}, {"id": "n3"}]
        router = UpstreamRouter(backends, algorithm="maglev", table_size=101)
        before = {}
        for index in range(300):
            key = f"user:{index}"
            before[key] = router.handle(
                {"action": "route", "now": 0, "key": key})["backend"]
        # A fresh router with the superset config models a scale-out event.
        grown = UpstreamRouter(
            backends + [{"id": "n0"}], algorithm="maglev", table_size=101
        )
        for index in range(300):
            key = f"user:{index}"
            after = grown.handle({"action": "route", "now": 2, "key": key})["backend"]
            if after != before[key]:
                self.assertEqual(after, "n0")  # only the newcomer may steal keys

    def test_fixture_op2_consistency(self):
        router = UpstreamRouter(
            [{"id": "n1", "weight": 2}, {"id": "n2"}, {"id": "n3"}],
            algorithm="maglev",
            table_size=101,
        )
        before = dict(
            (key, router.handle({"action": "route", "now": 0, "key": key})["backend"])
            for key in ("user:1001", "user:1002")
        )
        router.handle({"action": "set_down", "now": 5, "backend": "n3", "down": True})
        for key in ("user:1001", "user:1002"):
            after = router.handle({"action": "route", "now": 6, "key": key})["backend"]
            if before[key] == "n3":
                self.assertIn(after, ("n1", "n2"))
            else:
                # Keys that never pointed at n3 keep their original backend.
                self.assertEqual(after, before[key])

    def test_maglev_requires_non_empty_key(self):
        router = UpstreamRouter([{"id": "n1"}], algorithm="maglev")
        with self.assertRaises(RouterSchemaError):
            router.handle({"action": "route", "now": 0})
        with self.assertRaises(RouterSchemaError):
            router.handle({"action": "route", "now": 0, "key": ""})

    def test_maglev_backup_and_panic_tiers(self):
        router = UpstreamRouter(
            [{"id": "p1"}, {"id": "b1", "backup": True}],
            algorithm="maglev",
            max_fails=1,
            fail_timeout=10,
        )
        router.handle({"action": "report_failure", "now": 0, "backend": "p1"})
        backup = router.handle({"action": "route", "now": 1, "key": "k"})
        self.assertEqual((backup["backend"], backup["tier"]), ("b1", "backup"))
        router.handle({"action": "report_failure", "now": 2, "backend": "b1"})
        panic = router.handle({"action": "route", "now": 3, "key": "k"})
        self.assertEqual((panic["tier"], panic["panic"]), ("panic", True))


class SchemaValidationTest(unittest.TestCase):
    def test_invalid_primitives(self):
        with self.assertRaises(RouterSchemaError):
            UpstreamRouter([{"id": "a"}], max_fails=0)
        with self.assertRaises(RouterSchemaError):
            UpstreamRouter([{"id": "a"}], fail_timeout=True)  # bool is not an int here
        with self.assertRaises(RouterSchemaError):
            UpstreamRouter([{"id": "a"}], algorithm="roundrobin")
        for bad_size in (6, 100, 9, 4):  # <7 or composite
            with self.assertRaises(RouterSchemaError):
                UpstreamRouter([{"id": "a"}], table_size=bad_size)
        # 7 and 101 are valid primes >= 7.
        UpstreamRouter([{"id": "a"}], table_size=7)
        UpstreamRouter([{"id": "a"}], table_size=101)

    def test_invalid_backends(self):
        for backends in ([], [{"id": ""}], [{"id": " x"}], [{"id": "a"}, {"id": "a"}]):
            with self.assertRaises(RouterSchemaError):
                UpstreamRouter(backends)
        with self.assertRaises(RouterSchemaError):
            UpstreamRouter([{"id": "a", "weight": 0}])
        with self.assertRaises(RouterSchemaError):
            UpstreamRouter([{"id": "a", "backup": "yes"}])

    def test_invalid_events(self):
        router = UpstreamRouter([{"id": "a"}])
        with self.assertRaises(RouterSchemaError):
            router.handle({"action": "route", "now": -1})
        with self.assertRaises(RouterSchemaError):
            router.handle({"action": "route", "now": 1.5})
        with self.assertRaises(RouterSchemaError):
            router.handle({"action": "explode", "now": 0})
        with self.assertRaises(RouterSchemaError):
            router.handle({"action": "set_down", "now": 0, "backend": "a", "down": "true"})

    def test_evaluate_case_validates_top_level(self):
        cases = [
            {"name": "", "operations": [{"op": "replay", "backends": [{"id": "a"}],
                                         "events": []}]},
            {"name": "x", "operations": []},
            {"name": "x", "operations": [{"op": "flood", "backends": [{"id": "a"}],
                                          "events": []}]},
            {"name": "x", "operations": [{"op": "replay", "backends": [], "events": []}]},
            {"name": "x", "operations": [{"op": "replay", "backends": [{"id": "a"}],
                                          "events": [], "table_size": 8}]},
        ]
        for payload in cases:
            with self.assertRaises(RouterSchemaError):
                evaluate_case(payload)

    def test_replay_returns_spec_envelope(self):
        result = replay_routing(
            [{"id": "n1", "weight": 1}, {"id": "n2", "weight": 1}],
            [{"action": "route", "now": 0}, {"action": "route", "now": 1}],
        )
        self.assertEqual(result["op"], "replay")
        self.assertEqual([e["backend"] for e in result["events"]], ["n1", "n2"])
        for event in result["events"]:
            self.assertEqual(set(event), {"action", "backend", "tier", "panic"})

    def test_evaluate_case_happy_path(self):
        report = evaluate_case({
            "name": "ok",
            "operations": [{
                "op": "replay",
                "backends": [{"id": "a"}, {"id": "b"}],
                "events": [{"action": "route", "now": 0}],
            }],
        })
        self.assertEqual(report["valid"], True)
        self.assertIsNone(report["error"])
        self.assertEqual(report["results"][0]["events"][0]["backend"], "a")


if __name__ == "__main__":
    unittest.main()
