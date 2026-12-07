import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from loraserve import evaluate

ROOT = Path(__file__).resolve().parents[1]


def base_config(**over):
    cfg = {
        "total_pages": 100,
        "page_size": 1,
        "unit_weight": 1,
        "tokens_per_page": 1,
        "max_batch_tokens": 100,
        "max_active_adapters": 10,
        "aging": 4,
        "max_ticks": 30,
    }
    cfg.update(over)
    return cfg


def fixture(cfg=None, adapters=None, requests=None):
    return {
        "config": base_config(**(cfg or {})),
        "adapters": adapters if adapters is not None else {"a": 1},
        "requests": requests if requests is not None else [],
    }


def event_map(result):
    return {row["tick"]: row for row in result["ticks"]}


class ReplayTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "fixtures/basic_loraserve.json"
        self.data = json.loads(path.read_text(encoding="utf-8"))

    def test_single_request_finishes(self):
        result = evaluate(self.data)
        self.assertEqual(result["requests"]["a"], {"status": "completed", "generated": 2})
        self.assertEqual(result["ticks"][2]["completed"], ["a"])

    def test_initial_page_counts(self):
        pages = evaluate(self.data)["ticks"][0]["pages"]
        self.assertEqual((pages["kv"], pages["adapters"], pages["used"]), (1, 1, 2))

    def test_empty_request_list(self):
        self.data["requests"] = []
        self.assertEqual(evaluate(self.data)["ticks"], [])


class BucketingAndPagesTests(unittest.TestCase):
    def test_same_rank_counts_aggregate_and_cache_hit(self):
        data = fixture(
            adapters={"a": 1},
            requests=[
                {"id": "x", "adapter": "a", "arrival": 0, "prompt_tokens": 1,
                 "max_new_tokens": 2, "priority": 0},
                {"id": "y", "adapter": "a", "arrival": 0, "prompt_tokens": 1,
                 "max_new_tokens": 2, "priority": 0},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        self.assertEqual(rows[0]["admitted"], ["x", "y"])
        self.assertEqual(rows[0]["ranks"], {})
        self.assertEqual(rows[0]["pages"],
                         {"used": 3, "kv": 2, "adapters": 1, "utilization": 0.03})
        self.assertEqual(rows[0]["resident"], ["a"])
        self.assertEqual(rows[0]["pinned"], ["a"])
        # Both decode on tick 1 and share the rank bucket.
        self.assertEqual(rows[1]["decoded"], ["x", "y"])
        self.assertEqual(rows[1]["ranks"], {1: 2})
        self.assertEqual(rows[1]["pages"]["kv"], 4)
        # Completion tick frees KV but keeps the adapter resident/idle.
        self.assertEqual(rows[2]["completed"], ["x", "y"])
        self.assertEqual(rows[2]["ranks"], {1: 2})
        self.assertEqual(rows[2]["pages"]["kv"], 0)
        self.assertEqual(rows[2]["pages"]["adapters"], 1)
        self.assertEqual(rows[2]["resident"], ["a"])
        self.assertEqual(rows[2]["pinned"], [])
        self.assertEqual(res["requests"]["x"], {"status": "completed", "generated": 2})
        self.assertEqual(res["requests"]["y"], {"status": "completed", "generated": 2})
        self.assertEqual(res["metrics"]["cache_hit_rate"], 0.5)
        self.assertEqual(res["metrics"]["avg_queue_delay"], 0.0)

    def test_page_boundary_growth_and_utilization_bounds(self):
        # tokens_per_page=2, prompt=2 -> 1 KV page at admission; the first
        # decode (length 3) crosses into a second page.
        data = json.loads((ROOT / "fixtures/basic_loraserve.json").read_text())
        res = evaluate(data)
        rows = event_map(res)
        self.assertEqual(rows[0]["pages"]["kv"], 1)
        self.assertEqual(rows[1]["pages"]["kv"], 2)
        for row in res["ticks"]:
            p = row["pages"]
            self.assertEqual(p["used"], p["kv"] + p["adapters"])
            self.assertGreaterEqual(p["utilization"], 0.0)
            self.assertLessEqual(p["utilization"], 1.0)
            self.assertEqual(row["resident"], sorted(row["resident"]))
            self.assertEqual(row["pinned"], sorted(row["pinned"]))


class QueueOrderTests(unittest.TestCase):
    def test_priority_dominates_queue_order(self):
        data = fixture(
            cfg={"total_pages": 100, "max_batch_tokens": 100,
                 "max_active_adapters": 10},
            adapters={"warm": 1, "cold": 8},
            requests=[
                {"id": "z-low", "adapter": "cold", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
                {"id": "a-high", "adapter": "warm", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 5},
                {"id": "b-mid", "adapter": "cold", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 2},
            ],
        )
        res = evaluate(data)
        self.assertEqual(res["ticks"][0]["admitted"], ["a-high", "b-mid", "z-low"])

    def test_uncached_pages_tie_break_and_id_tie_break(self):
        # Pre-warm adapter w with a long request; at tick 1 two equal-priority
        # arrivals compete: the warm adapter (0 uncached pages) goes first.
        data = fixture(
            cfg={"max_ticks": 12},
            adapters={"w": 1, "c": 8},
            requests=[
                {"id": "warm0", "adapter": "w", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 6, "priority": 0},
                {"id": "cw", "adapter": "w", "arrival": 1,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
                {"id": "cc", "adapter": "c", "arrival": 1,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
                # Same adapter/priority/arrival -> id ascending.
                {"id": "zz", "adapter": "c", "arrival": 2,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
                {"id": "aa", "adapter": "c", "arrival": 2,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        self.assertEqual(rows[0]["admitted"], ["warm0"])
        self.assertEqual(rows[1]["admitted"], ["cw", "cc"])
        # At tick 2 the c adapter is still resident (loaded by cc at t1 and
        # never evicted under the large pool), so both new c requests have
        # zero uncached pages and the id tie-break orders aa before zz.
        self.assertEqual(rows[2]["admitted"], ["aa", "zz"])


class AgingAndConcurrencyTests(unittest.TestCase):
    def test_aging_head_block_stops_all_admission(self):
        data = fixture(
            cfg={"total_pages": 100, "page_size": 1, "unit_weight": 1,
                 "tokens_per_page": 1, "max_batch_tokens": 100,
                 "max_active_adapters": 1, "aging": 2, "max_ticks": 25},
            adapters={"A": 1, "B": 1},
            requests=[
                {"id": "runA", "adapter": "A", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 20, "priority": 10},
                {"id": "ageB", "adapter": "B", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
                {"id": "sameA", "adapter": "A", "arrival": 3,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        # runA (high priority) takes the single active-adapter slot at t0.
        self.assertEqual(rows[0]["admitted"], ["runA"])
        # ageB reaches aging at t2 but its new adapter B cannot pass the
        # concurrency cap; at t3 the aged head blocks and sameA (which could
        # share pinned adapter A) is not admitted either.
        self.assertEqual(rows[2]["admitted"], [])
        self.assertEqual(rows[3]["admitted"], [])
        # sameA cannot enter before t21: it is absent from every earlier
        # admission list even though it shares the pinned adapter A.
        early_admissions = [
            rid for t, row in rows.items() if t < 21 for rid in row["admitted"]
        ]
        self.assertNotIn("sameA", early_admissions)
        # runA finishes at t20 and the aged B enters the freed slot.
        self.assertEqual(rows[20]["completed"], ["runA"])
        self.assertEqual(rows[20]["admitted"], ["ageB"])
        # B finishes at t21; the aged sameA then enters (weights cached).
        self.assertEqual(rows[21]["completed"], ["ageB"])
        self.assertEqual(rows[21]["admitted"], ["sameA"])
        self.assertEqual(rows[22]["completed"], ["sameA"])
        self.assertEqual(res["requests"]["sameA"],
                         {"status": "completed", "generated": 1})
        self.assertEqual(res["metrics"]["avg_queue_delay"], (0 + 20 + 18) / 3)
        self.assertAlmostEqual(res["metrics"]["cache_hit_rate"], 1 / 3)
        self.assertEqual(res["metrics"]["preemptions"], 0)


class ReclamationTests(unittest.TestCase):
    def test_lru_eviction_order_and_same_tick_id_tie(self):
        # Two adapters whose requests decoded in the same tick share the
        # last-use tick; the ID tie-break evicts alpha first, then zebra.
        data = fixture(
            cfg={"total_pages": 8, "page_size": 1, "unit_weight": 1,
                 "tokens_per_page": 100, "max_batch_tokens": 100,
                 "max_active_adapters": 10, "max_ticks": 6},
            adapters={"alpha": 2, "zebra": 2, "cold": 6},
            requests=[
                {"id": "ra", "adapter": "alpha", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 1},
                {"id": "rz", "adapter": "zebra", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 1},
                {"id": "rc", "adapter": "cold", "arrival": 2,
                 "prompt_tokens": 1, "max_new_tokens": 1},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        self.assertEqual(rows[1]["completed"], ["ra", "rz"])
        self.assertEqual(rows[2]["evicted"], ["alpha", "zebra"])
        self.assertEqual(rows[2]["resident"], ["cold"])
        self.assertEqual(res["metrics"]["evictions"], 2)

    def test_preemption_prefers_low_priority_then_recent(self):
        data = fixture(
            cfg={"total_pages": 12, "page_size": 1, "unit_weight": 1,
                 "tokens_per_page": 1, "max_batch_tokens": 100,
                 "max_active_adapters": 10, "max_ticks": 5},
            adapters={"A": 1, "B": 1, "C": 1},
            requests=[
                {"id": "vlo", "adapter": "A", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 30, "priority": 0},
                {"id": "vhi", "adapter": "B", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 30, "priority": 5},
                {"id": "new", "adapter": "C", "arrival": 4,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        self.assertEqual(rows[0]["admitted"], ["vhi", "vlo"])
        # At t4 the pool is full from growing KV; the newcomer's admission
        # reclaims a victim: lowest priority (vlo) is preempted first.
        self.assertEqual(rows[4]["preempted"], ["vlo"])
        self.assertEqual(rows[4]["admitted"], ["new"])
        self.assertEqual(rows[4]["pinned"], ["B", "C"])
        self.assertEqual(res["metrics"]["preemptions"], 1)
        self.assertEqual(res["error"]["code"], "TICK_LIMIT")

    def test_preempted_request_resumes_and_completes(self):
        data = fixture(
            cfg={"total_pages": 10, "page_size": 1, "unit_weight": 1,
                 "tokens_per_page": 1, "max_batch_tokens": 100,
                 "max_active_adapters": 10, "max_ticks": 30},
            adapters={"A": 1, "B": 1},
            requests=[
                {"id": "V", "adapter": "A", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 8, "priority": 0},
                {"id": "N", "adapter": "B", "arrival": 7,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        self.assertEqual(rows[7]["preempted"], ["V"])
        self.assertEqual(rows[7]["admitted"], ["N"])
        # N finishes at t8 and V is re-admitted as a resume (cache hit).
        self.assertEqual(rows[8]["completed"], ["N"])
        self.assertEqual(rows[8]["admitted"], ["V"])
        self.assertEqual(rows[8]["pages"]["utilization"], 1.0)
        # V preserves its progress (generated was 7) and finishes at t9.
        self.assertEqual(rows[9]["completed"], ["V"])
        self.assertEqual(res["requests"]["V"], {"status": "completed", "generated": 8})
        self.assertEqual(res["requests"]["N"], {"status": "completed", "generated": 1})
        self.assertEqual(res["metrics"]["preemptions"], 1)
        self.assertEqual(res["metrics"]["evictions"], 0)
        self.assertAlmostEqual(res["metrics"]["cache_hit_rate"], 1 / 3)
        self.assertNotIn("error", res)


class BudgetAndRecencyTests(unittest.TestCase):
    def test_shared_batch_budget_blocks_head_until_next_round(self):
        # BB=4: the prompt-3 head consumes 3 tokens at t0, leaving 1, so the
        # prompt-2 tail is head-of-line blocked; after one decode round the
        # decode costs 1 and the tail's prompt (2) fits the remaining 3.
        data = fixture(
            cfg={"total_pages": 50, "max_batch_tokens": 4, "max_ticks": 6},
            adapters={"a": 1},
            requests=[
                {"id": "a-big", "adapter": "a", "arrival": 0,
                 "prompt_tokens": 3, "max_new_tokens": 5, "priority": 0},
                {"id": "b-small", "adapter": "a", "arrival": 0,
                 "prompt_tokens": 2, "max_new_tokens": 1, "priority": 0},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        self.assertEqual(rows[0]["admitted"], ["a-big"])
        self.assertEqual(rows[1]["admitted"], ["b-small"])
        self.assertEqual(rows[2]["completed"], ["b-small"])
        self.assertEqual(rows[5]["completed"], ["a-big"])
        # b-small waited one tick for budget -> mean delay (0 + 1) / 2.
        self.assertEqual(res["metrics"]["avg_queue_delay"], 0.5)
        self.assertEqual(res["metrics"]["cache_hit_rate"], 0.5)
        self.assertNotIn("error", res)

    def test_preemption_recency_tie_break_same_priority(self):
        data = fixture(
            cfg={"total_pages": 14, "page_size": 1, "unit_weight": 1,
                 "tokens_per_page": 1, "max_batch_tokens": 100,
                 "max_active_adapters": 10, "aging": 4, "max_ticks": 7},
            adapters={"A": 1, "B": 1, "C": 1},
            requests=[
                {"id": "old", "adapter": "A", "arrival": 0,
                 "prompt_tokens": 1, "max_new_tokens": 40, "priority": 0},
                {"id": "newer", "adapter": "B", "arrival": 2,
                 "prompt_tokens": 1, "max_new_tokens": 40, "priority": 0},
                {"id": "wait", "adapter": "C", "arrival": 6,
                 "prompt_tokens": 1, "max_new_tokens": 1, "priority": 0},
            ],
        )
        res = evaluate(data)
        rows = event_map(res)
        # Equal priority: the most recently admitted runner (newer, t2) is
        # the preemption victim when the t6 newcomer needs pages.
        self.assertEqual(rows[6]["preempted"], ["newer"])
        self.assertEqual(rows[6]["admitted"], ["wait"])
        self.assertEqual(res["metrics"]["preemptions"], 1)
        self.assertEqual(res["error"]["code"], "TICK_LIMIT")


class RejectionAndErrorTests(unittest.TestCase):
    def test_capacity_rejected_early_at_arrival(self):
        data = fixture(
            cfg={"total_pages": 4},
            adapters={"big": 10},
            requests=[{"id": "z", "adapter": "big", "arrival": 0,
                       "prompt_tokens": 1, "max_new_tokens": 1}],
        )
        res = evaluate(data)
        self.assertEqual(res["ticks"][0]["rejected"], ["z"])
        self.assertEqual(res["requests"]["z"],
                         {"status": "rejected", "generated": 0, "reason": "capacity"})
        self.assertEqual(res["metrics"]["avg_queue_delay"], 0)
        self.assertEqual(res["metrics"]["cache_hit_rate"], 0)

    def test_batch_rejected_when_prompt_exceeds_budget(self):
        data = fixture(
            cfg={"total_pages": 100, "max_batch_tokens": 3},
            adapters={"a": 1},
            requests=[{"id": "p", "adapter": "a", "arrival": 0,
                       "prompt_tokens": 5, "max_new_tokens": 1}],
        )
        res = evaluate(data)
        self.assertEqual(res["ticks"][0]["rejected"], ["p"])
        self.assertEqual(res["requests"]["p"]["reason"], "batch")

    def test_error_codes(self):
        good_cfg = base_config()
        cases = [
            ([], "BAD_FIXTURE"),
            ({"adapters": {"a": 1}, "requests": []}, "BAD_CONFIG"),
            ({"config": dict(good_cfg, total_pages=0),
              "adapters": {"a": 1}, "requests": []}, "BAD_CONFIG"),
            ({"config": dict(good_cfg, aging=0),
              "adapters": {"a": 1}, "requests": []}, "BAD_CONFIG"),
            ({"config": good_cfg, "adapters": {"a": 0}, "requests": []},
             "BAD_CONFIG"),
            ({"config": good_cfg, "adapters": {"a": 1},
              "requests": [{"id": "x", "adapter": "a", "arrival": -1,
                            "prompt_tokens": 1, "max_new_tokens": 1}]},
             "BAD_REQUEST"),
            ({"config": good_cfg, "adapters": {"a": 1},
              "requests": [{"id": "x", "adapter": "a", "arrival": 0,
                            "prompt_tokens": 0, "max_new_tokens": 1}]},
             "BAD_REQUEST"),
            ({"config": good_cfg, "adapters": {"a": 1},
              "requests": [
                  {"id": "x", "adapter": "a", "arrival": 0,
                   "prompt_tokens": 1, "max_new_tokens": 1},
                  {"id": "x", "adapter": "a", "arrival": 0,
                   "prompt_tokens": 1, "max_new_tokens": 1}]},
             "BAD_REQUEST"),
            ({"config": good_cfg, "adapters": {"a": 1},
              "requests": [{"id": "x", "adapter": "ghost", "arrival": 0,
                            "prompt_tokens": 1, "max_new_tokens": 1}]},
             "UNKNOWN_ADAPTER"),
        ]
        for data, code in cases:
            with self.subTest(code=code):
                self.assertEqual(evaluate(data)["error"]["code"], code)

    def test_tick_limit_keeps_partial_result(self):
        data = json.loads((ROOT / "fixtures/basic_loraserve.json").read_text())
        data["config"]["max_ticks"] = 2
        res = evaluate(data)
        self.assertEqual(res["error"]["code"], "TICK_LIMIT")
        self.assertEqual(len(res["ticks"]), 2)
        self.assertEqual(res["requests"]["a"], {"status": "running", "generated": 1})
        self.assertIn("metrics", res)

    def test_cli_exit_codes_and_json(self):
        cli = ROOT / "loraserve_check.py"
        proc = subprocess.run(
            [sys.executable, str(cli), "--json",
             str(ROOT / "fixtures/basic_loraserve.json")],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertNotIn("error", parsed)
        self.assertEqual(len(parsed["ticks"]), 3)

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write("{not valid json")
            bad_path = fh.name
        try:
            proc = subprocess.run([sys.executable, str(cli), bad_path],
                                 capture_output=True, text=True, cwd=str(ROOT))
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stdout)["error"]["code"], "BAD_FIXTURE")
        finally:
            Path(bad_path).unlink(missing_ok=True)

        proc = subprocess.run([sys.executable, str(cli)],
                               capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(proc.returncode, 2)
