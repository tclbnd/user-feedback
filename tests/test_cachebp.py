import json
import tempfile
import unittest
from pathlib import Path

from cachebp import PlanError, evaluate_case
from cachebp.engine import TTL_SECONDS, combo_key, load_plan, load_turns, simulate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
PRICE = {"base_per_mtok": 3, "write_5m": 1.25, "write_1h": 2.0, "read": 0.1}


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def block(bid, tokens, hash_=None, text=None):
    data = {"id": bid, "tokens": tokens}
    if hash_ is not None:
        data["hash"] = hash_
    else:
        data["text"] = text if text is not None else "t:" + bid
    return data


def turn(at, blocks, breakpoints=None):
    return {"at": at, "blocks": blocks, "breakpoints": breakpoints or []}


def bp(bid, ttl):
    return {"block": bid, "ttl": ttl}


def case(turns, **kw):
    payload = {"name": "unit", "pricing": PRICE, "turns": turns}
    payload.update(kw)
    return payload


class BasicBillingTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_cachebp.json")
        self.assertEqual([t["hit_block"] for t in rep["turns"]], [None, "tools", "tools"])
        self.assertEqual([t["write_5m_tokens"] for t in rep["turns"]], [2300, 0, 0])
        self.assertEqual([t["cost"] for t in rep["turns"]], [0.008985, 0.0021, 0.00282])
        self.assertEqual(rep["totals"]["cost"], 0.013905)
        self.assertIsNone(rep["plan"])

    def test_missing_pricing(self):
        with self.assertRaises(PlanError):
            evaluate_case({"name": "t", "turns": [{"at": 0, "blocks": [{"id": "a", "tokens": 5, "hash": "h"}]}]})


class StrictFixtureTest(unittest.TestCase):
    """The reconciliation target: every replay round must match the provider bill."""

    def setUp(self):
        self.rep = load("strict_cachebp.json")

    def test_per_turn_hits_and_tokens(self):
        rep = self.rep
        self.assertEqual([t["hit_block"] for t in rep["turns"]],
                         [None, "doc", "sys", "sys", None])
        self.assertEqual([t["read_tokens"] for t in rep["turns"]], [0, 5600, 2000, 2000, 0])
        # Incremental tiered writes instead of whole-prefix rewrites.
        self.assertEqual([t["write_1h_tokens"] for t in rep["turns"]], [2000, 0, 0, 0, 0])
        self.assertEqual([t["write_5m_tokens"] for t in rep["turns"]],
                         [3800, 750, 4750, 5080, 0])
        self.assertEqual([t["uncached_tokens"] for t in rep["turns"]], [0, 0, 0, 0, 400])

    def test_per_turn_costs_half_up(self):
        # 14975 weighted tokens -> 0.044925 / 10 ... 0.0044925 rounds HALF_UP.
        self.assertEqual([t["cost"] for t in self.rep["turns"]],
                         [0.02625, 0.004493, 0.018413, 0.01965, 0.0012])

    def test_totals_accumulate_exact_amounts_before_rounding(self):
        totals = self.rep["totals"]
        self.assertEqual(totals["read_tokens"], 9600)
        self.assertEqual(totals["write_5m_tokens"], 14380)
        self.assertEqual(totals["write_1h_tokens"], 2000)
        self.assertEqual(totals["uncached_tokens"], 400)
        # Sum of already-rounded per-turn costs would be 0.070006; the spec
        # accumulates exact amounts first, giving 0.070005.
        self.assertEqual(round(sum(t["cost"] for t in self.rep["turns"]), 6), 0.070006)
        self.assertEqual(totals["cost"], 0.070005)

    def test_private_exact_field_is_not_emitted(self):
        for t in self.rep["turns"]:
            self.assertNotIn("_cost_exact", t)

    def test_plan_picks_multi_breakpoint_layout(self):
        plan = self.rep["plan"]
        self.assertEqual(plan["breakpoints"],
                         [{"block": "sys", "ttl": "1h"}, {"block": "u1", "ttl": "5m"}])
        self.assertEqual(plan["total_cost"], 0.06723)
        self.assertEqual(plan["baseline_cost"], 0.070005)
        self.assertEqual(plan["saving"], 0.002775)
        # 1 empty + 4*2 single + (4 ttl combos - 1 ordering violation) * 6 pairs.
        self.assertEqual(plan["evaluated"], 27)


class FreshnessTest(unittest.TestCase):
    def _one_bp_case(self, times, ttl="5m"):
        turns = [turn(at, [block("a", 2000, hash_="ha"), block("b", 500)],
                       [bp("a", ttl)]) for at in times]
        return evaluate_case(case(turns))

    def test_age_equal_to_ttl_is_stale_rfc9111(self):
        # RFC 9111 4.2: fresh iff age < lifetime; age == 300 is expired.
        rep = self._one_bp_case([0, TTL_SECONDS["5m"]])
        self.assertEqual([t["hit_block"] for t in rep["turns"]], [None, None])
        self.assertEqual([t["write_5m_tokens"] for t in rep["turns"]], [2000, 2000])

    def test_age_one_second_inside_ttl_is_fresh(self):
        rep = self._one_bp_case([0, TTL_SECONDS["5m"] - 1])
        self.assertEqual([t["hit_block"] for t in rep["turns"]], [None, "a"])
        self.assertEqual([t["read_tokens"] for t in rep["turns"]], [0, 2000])

    def test_read_hit_renews_freshness_window(self):
        rep = self._one_bp_case([0, 200, 499])
        self.assertEqual([t["hit_block"] for t in rep["turns"]], [None, "a", "a"])

    def test_without_renewal_window_slides_to_expiry(self):
        rep = self._one_bp_case([0, 200, 500])
        # The 200s hit renewed the entry; 500-200 == 300 means it is stale now.
        self.assertEqual([t["hit_block"] for t in rep["turns"]], [None, "a", None])

    def test_1h_and_5m_tiers_expire_independently(self):
        turns = [
            turn(0, [block("sys", 2000, hash_="hs"), block("doc", 2000, hash_="hd")],
                 [bp("sys", "1h"), bp("doc", "5m")]),
            turn(300, [block("sys", 2000, hash_="hs"), block("doc", 2000, hash_="hd")],
                 [bp("sys", "1h"), bp("doc", "5m")]),
        ]
        rep = evaluate_case(case(turns))
        t0, t1 = rep["turns"]
        self.assertEqual(t0["write_1h_tokens"], 2000)
        self.assertEqual(t0["write_5m_tokens"], 2000)
        # 5m entry is exactly expired, 1h entry is still fresh.
        self.assertEqual(t1["hit_block"], "sys")
        self.assertEqual(t1["read_tokens"], 2000)
        self.assertEqual(t1["write_5m_tokens"], 2000)
        self.assertEqual(t1["write_1h_tokens"], 0)

    def test_1h_boundary_uses_3600_seconds(self):
        rep = self._one_bp_case([0, TTL_SECONDS["1h"] - 1], ttl="1h")
        self.assertEqual(rep["turns"][1]["hit_block"], "a")
        expired = self._one_bp_case([0, TTL_SECONDS["1h"]], ttl="1h")
        self.assertIsNone(expired["turns"][1]["hit_block"])


class ContentChainTest(unittest.TestCase):
    def test_changed_block_invalidates_every_prefix_containing_it(self):
        turns = [
            turn(0, [block("sys", 2000, hash_="hs"), block("tools", 600, hash_="v1"),
                     block("doc", 3000, hash_="hd")],
                 [bp("sys", "1h"), bp("doc", "5m")]),
            turn(100, [block("sys", 2000, hash_="hs"), block("tools", 600, hash_="v2"),
                       block("doc", 3000, hash_="hd")],
                 [bp("sys", "1h"), bp("doc", "5m")]),
        ]
        rep = evaluate_case(case(turns))
        t1 = rep["turns"][1]
        # sys prefix chain is unchanged; the doc chain now contains tools v2.
        self.assertEqual(t1["hit_block"], "sys")
        self.assertEqual(t1["read_tokens"], 2000)
        self.assertEqual(t1["write_5m_tokens"], 3600)  # incremental only
        self.assertEqual(t1["uncached_tokens"], 0)

    def test_same_ids_with_same_hashes_keep_hitting(self):
        turns = [
            turn(0, [block("a", 2000, hash_="ha")], [bp("a", "5m")]),
            turn(10, [block("a", 2000, hash_="ha")], [bp("a", "5m")]),
        ]
        rep = evaluate_case(case(turns))
        self.assertEqual(rep["turns"][1]["hit_block"], "a")


class IncrementalWriteTest(unittest.TestCase):
    def test_multiple_breakpoints_bill_only_incremental_tokens(self):
        turns = [turn(0, [block("a", 2000, hash_="ha"), block("b", 2000, hash_="hb"),
                          block("c", 500, hash_="hc")],
                      [bp("a", "1h"), bp("b", "5m")])]
        rep = evaluate_case(case(turns))
        t0 = rep["turns"][0]
        self.assertEqual(t0["write_1h_tokens"], 2000)
        self.assertEqual(t0["write_5m_tokens"], 2000)
        self.assertEqual(t0["uncached_tokens"], 500)

    def test_sub_threshold_prefix_is_not_written_and_stays_uncached(self):
        turns = [
            turn(0, [block("mini", 300, hash_="hm"), block("q", 100, text="hi")],
                 [bp("mini", "5m")]),
            turn(60, [block("mini", 300, hash_="hm"), block("q", 100, text="hi")],
                 [bp("mini", "5m")]),
        ]
        rep = evaluate_case(case(turns))
        for t in rep["turns"]:
            self.assertIsNone(t["hit_block"])
            self.assertEqual(t["write_5m_tokens"], 0)
            self.assertEqual(t["uncached_tokens"], 400)

    def test_skipped_short_breakpoint_does_not_advance_coverage(self):
        turns = [turn(0, [block("mini", 300, hash_="hm"), block("big", 2000, hash_="hb")],
                      [bp("mini", "5m"), bp("big", "5m")])]
        rep = evaluate_case(case(turns, min_cacheable=1024))
        t0 = rep["turns"][0]
        # big writes the full 2300, not 2300 - 300.
        self.assertEqual(t0["write_5m_tokens"], 2300)
        self.assertEqual(t0["uncached_tokens"], 0)


class LookbackTest(unittest.TestCase):
    def test_breakpoint_outside_lookback_window_is_inactive(self):
        blocks = [block("b" + str(i), 1000, hash_="h" + str(i)) for i in range(4)]
        turns = [
            turn(0, blocks, [bp("b1", "5m")]),
            turn(10, [dict(b) for b in blocks], [bp("b1", "5m")]),
        ]
        rows = simulate(load_turns(json.loads(json.dumps(turns))), PRICE,
                        lookback=2, min_cacheable=1024)
        for t in rows:
            self.assertIsNone(t["hit_block"])
            self.assertEqual(t["write_5m_tokens"], 0)
            self.assertEqual(t["uncached_tokens"], 4000)

    def test_breakpoint_inside_lookback_window_is_active(self):
        blocks = [block("b" + str(i), 1000, hash_="h" + str(i)) for i in range(4)]
        turns = [
            turn(0, blocks, [bp("b3", "5m")]),
            turn(10, [dict(b) for b in blocks], [bp("b3", "5m")]),
        ]
        rows = simulate(load_turns(json.loads(json.dumps(turns))), PRICE,
                        lookback=2, min_cacheable=1024)
        self.assertEqual(rows[0]["write_5m_tokens"], 4000)
        self.assertEqual(rows[1]["hit_block"], "b3")
        self.assertEqual(rows[1]["read_tokens"], 4000)


class SchemaValidationTest(unittest.TestCase):
    def _blocks(self):
        return [block("a", 2000, hash_="ha"), block("b", 1000, hash_="hb")]

    def assert_invalid(self, payload):
        with self.assertRaises(PlanError):
            evaluate_case(payload)

    def test_bad_ttl(self):
        self.assert_invalid(case([turn(0, self._blocks(), [bp("a", "7m")])]))

    def test_1h_after_5m_is_rejected(self):
        # In block order a comes before b, so a 5m at a followed by 1h at b
        # puts the 1h breakpoint after the 5m one and must be rejected.
        self.assert_invalid(case([turn(0, self._blocks(),
                                       [bp("a", "5m"), bp("b", "1h")])]))

    def test_breakpoint_list_order_does_not_matter_only_block_order(self):
        # Typed in reverse list order, but in block order it is still 1h then
        # 5m, which is allowed.
        rep = evaluate_case(case([turn(0, self._blocks(),
                                        [bp("b", "5m"), bp("a", "1h")])]))
        self.assertTrue(rep["valid"])

    def test_duplicate_block_id(self):
        blocks = [block("a", 10, hash_="h1"), block("a", 20, hash_="h2")]
        self.assert_invalid(case([turn(0, blocks)]))

    def test_non_monotonic_at(self):
        self.assert_invalid(case([turn(10, self._blocks()), turn(9, self._blocks())]))

    def test_block_needs_exactly_one_of_hash_or_text(self):
        self.assert_invalid(case([turn(0, [{"id": "a", "tokens": 10}])]))
        self.assert_invalid(case([turn(0, [{"id": "a", "tokens": 10,
                                            "hash": "h", "text": "x"}])]))

    def test_too_many_breakpoints_and_unknown_block(self):
        blocks = [block("b" + str(i), 1000, hash_="h" + str(i)) for i in range(5)]
        self.assert_invalid(case([turn(0, blocks, [bp("b" + str(i), "5m")
                                                   for i in range(5)])]))
        self.assert_invalid(case([turn(0, blocks, [bp("ghost", "5m")])]))

    def test_pricing_multipliers(self):
        good = case([turn(0, self._blocks())])
        good["pricing"] = dict(PRICE, read=0)
        evaluate_case(good)  # zero multiplier is allowed
        bad = case([turn(0, self._blocks())])
        bad["pricing"] = dict(PRICE, write_5m=-0.1)
        self.assert_invalid(bad)

    def test_plan_candidate_validation(self):
        turns = [turn(0, self._blocks())]
        base = case(turns)
        base["plan"] = {"candidates": ["ghost"], "max_breakpoints": 1}
        self.assert_invalid(base)
        base = case(turns)
        base["plan"] = {"candidates": ["a", "a"], "max_breakpoints": 1}
        self.assert_invalid(base)
        base = case(turns)
        base["plan"] = {"candidates": ["a"], "max_breakpoints": 5}
        self.assert_invalid(base)
        base = case(turns)
        base["plan"] = {"candidates": ["a"], "max_breakpoints": 1, "ttls": ["7m"]}
        self.assert_invalid(base)

    def test_plan_schema_loads_explicit_defaults(self):
        turns = [turn(0, self._blocks())]
        spec = load_plan({"candidates": ["a", "b"]}, load_turns(turns))
        self.assertEqual(spec["max_breakpoints"], 4)
        self.assertEqual(spec["ttls"], ["5m", "1h"])


class PlannerTest(unittest.TestCase):
    def _two_candidate_case(self):
        turns = [
            turn(0, [block("a", 2000, hash_="ha"), block("b", 2000, hash_="hb")],
                 [bp("a", "5m")]),
            turn(100, [block("a", 2000, hash_="ha"), block("b", 2000, hash_="hb")]),
        ]
        payload = case(turns)
        payload["plan"] = {"candidates": ["a", "b"], "max_breakpoints": 2}
        return evaluate_case(payload)

    def test_evaluated_counts_combos_and_skips_ordering_violation(self):
        rep = self._two_candidate_case()
        # size 0: 1, size 1: 2 candidates x 2 tiers = 4,
        # size 2: 4 tier products minus the (5m, 1h) ordering violation = 3.
        self.assertEqual(rep["plan"]["evaluated"], 8)

    def test_empty_combo_wins_tie_on_fewer_breakpoints(self):
        # With every tier at multiplier 1, caching never changes the weighted
        # token total: every combo ties on cost, so the tie-break rules must
        # pick the empty layout.
        turns = [turn(0, [block("a", 2000, hash_="ha")], [bp("a", "5m")])]
        payload = case(turns)
        payload["pricing"] = {"base_per_mtok": 3, "write_5m": 1, "write_1h": 1, "read": 1}
        payload["plan"] = {"candidates": ["a"], "max_breakpoints": 1}
        rep = evaluate_case(payload)
        self.assertEqual(rep["plan"]["breakpoints"], [])
        self.assertEqual(rep["plan"]["total_cost"], rep["plan"]["baseline_cost"])
        self.assertEqual(rep["plan"]["saving"], 0.0)

    def test_free_writes_legitimately_beat_uncached_multiplier_one(self):
        # Uncached tokens always bill at multiplier 1; zero write multipliers
        # make a breakpoint strictly cheaper than leaving tokens uncached.
        turns = [turn(0, [block("a", 2000, hash_="ha")])]
        payload = case(turns)
        payload["pricing"] = {"base_per_mtok": 3, "write_5m": 0, "write_1h": 0, "read": 0}
        payload["plan"] = {"candidates": ["a"], "max_breakpoints": 1}
        rep = evaluate_case(payload)
        self.assertEqual(rep["plan"]["breakpoints"], [{"block": "a", "ttl": "5m"}])
        self.assertEqual(rep["plan"]["total_cost"], 0.0)
        self.assertEqual(rep["plan"]["baseline_cost"], 0.006)
        self.assertEqual(rep["plan"]["saving"], 0.006)

    def test_single_tier_enumeration(self):
        turns = [turn(0, [block("a", 2000, hash_="ha"), block("b", 2000, hash_="hb")])]
        payload = case(turns)
        payload["plan"] = {"candidates": ["a", "b"], "max_breakpoints": 2, "ttls": ["5m"]}
        rep = evaluate_case(payload)
        self.assertEqual(rep["plan"]["evaluated"], 4)  # 1 + 2 + 1

    def test_combo_tie_break_key(self):
        k_small = combo_key(((0, "5m"),), ["a", "b"])
        k_big_index = combo_key(((1, "5m"),), ["a", "b"])
        k_one_hour = combo_key(((0, "1h"),), ["a", "b"])
        self.assertLess(k_small, k_big_index)          # candidate index order
        self.assertLess(k_small, k_one_hour)           # fewer 1h tiers
        k_pair = combo_key(((0, "1h"), (1, "5m")), ["a", "b"])
        k_empty = combo_key((), ["a", "b"])
        self.assertLess(k_empty, k_pair)               # fewer breakpoints
        self.assertEqual(k_small[2], ((0, 0),))

    def test_plan_replay_is_independent_of_baseline_cache(self):
        # Every plan combo is replayed from an empty cache; its cost must be
        # computed from its own layout rather than reusing baseline entries.
        rep = self._two_candidate_case()
        self.assertEqual(rep["plan"]["baseline_cost"], rep["totals"]["cost"])
        self.assertLessEqual(rep["plan"]["total_cost"], rep["plan"]["baseline_cost"])
        self.assertGreater(rep["plan"]["total_cost"], 0.0)


class CliTest(unittest.TestCase):
    def test_no_args_returns_usage_exit_2(self):
        from cachebp_check import main
        self.assertEqual(main([]), 2)

    def test_valid_and_invalid_files_exit_codes(self):
        from cachebp_check import main
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.json"
            good.write_text(json.dumps(case([turn(0, [block("a", 2000, hash_="ha")],
                                                    [bp("a", "5m")])])),
                            encoding="utf-8")
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"name": "x"}), encoding="utf-8")
            missing = Path(tmp) / "nope.json"
            self.assertEqual(main([str(good)]), 0)
            self.assertEqual(main([str(bad)]), 1)
            self.assertEqual(main([str(missing)]), 1)


if __name__ == "__main__":
    unittest.main()
