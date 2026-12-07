import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kvcacheh2o import run  # noqa: E402

CHECK = ROOT / "kvcacheh2o_check.py"
STRICT = ROOT / "fixtures" / "strict_kvcacheh2o.json"
BASIC = ROOT / "fixtures" / "basic_kvcacheh2o.json"


def make_fixture(**overrides):
    """A small 1-query-head / 1-kv-head replay with budget 1+1+1=3.

    Rows are hand-built so cumulative scores make the eviction decisions
    explicit: at t=3 the middle candidates are positions 1 and 2 and position 2
    has the lowest score; at t=4 the rolled recent window protects {4} and
    position 3 (the previous oldest recent token) becomes the victim.
    """
    doc = {
        "num_heads": 1,
        "num_kv_heads": 1,
        "sink_size": 1,
        "hh_size": 1,
        "recent_size": 1,
        "steps": [
            {"attn": [[1.0]]},
            {"attn": [[0.5, 0.5]]},
            {"attn": [[0.25, 0.25, 0.5]]},
            {"attn": [[0.1, 0.6, 0.1, 0.2]]},
            {"attn": [[0.1, 0.1, 0.1, 0.3, 0.4]]},
        ],
    }
    doc.update(overrides)
    return doc


def minimal_doc(**overrides):
    doc = {
        "num_heads": 1,
        "num_kv_heads": 1,
        "sink_size": 1,
        "hh_size": 1,
        "recent_size": 1,
        "steps": [],
    }
    doc.update(overrides)
    return doc


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-B", str(CHECK), *args],
        capture_output=True,
        text=True,
    )


class CliContract(unittest.TestCase):
    def test_basic_fixture(self):
        proc = run_cli(str(BASIC))
        rep = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(rep["final"][0]["retained"], [0, 1, 2, 3])

    def test_usage_error(self):
        proc = subprocess.run([sys.executable, "-B", str(CHECK)],
                              capture_output=True)
        self.assertEqual(proc.returncode, 2)

    def test_json_flag_is_accepted(self):
        for args in (["--json", str(BASIC)], [str(BASIC), "--json"]):
            proc = run_cli(*args)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rep = json.loads(proc.stdout)
            self.assertTrue(rep["valid"])

    def test_missing_file_is_invalid_fixture(self):
        proc = run_cli(str(ROOT / "does_not_exist.json"))
        self.assertEqual(proc.returncode, 1)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep, {"valid": False, "error": "INVALID_FIXTURE"})

    def test_bad_json_file_is_invalid_fixture(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT)) as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{not valid json", encoding="utf-8")
            proc = run_cli(str(path))
        self.assertEqual(proc.returncode, 1)
        rep = json.loads(proc.stdout)
        self.assertEqual(rep["error"], "INVALID_FIXTURE")

    def test_cli_reports_validation_error_codes(self):
        cases = [
            (minimal_doc(sink_size=-1), "INVALID_BUDGET"),
            (minimal_doc(num_heads=3, num_kv_heads=2), "HEAD_MISMATCH"),
            (minimal_doc(steps=[{"attn": [[0.5]]}]), "ATTN_NOT_NORMALIZED"),
            (minimal_doc(steps=[{"attn": [[1.0]]}, {"attn": [[1.0]]}]),
             "SEQ_OUT_OF_RANGE"),
            (minimal_doc(decay=0.0), "INVALID_DECAY"),
        ]
        with tempfile.TemporaryDirectory(dir=str(ROOT)) as tmp:
            for i, (doc, code) in enumerate(cases):
                path = Path(tmp) / f"invalid_{i}.json"
                path.write_text(json.dumps(doc), encoding="utf-8")
                proc = run_cli(str(path))
                self.assertEqual(proc.returncode, 1, (code, proc.stdout, proc.stderr))
                rep = json.loads(proc.stdout)
                self.assertEqual(rep, {"valid": False, "error": code})

    def test_json_flag_without_fixture_is_usage_error(self):
        proc = subprocess.run([sys.executable, "-B", str(CHECK), "--json"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)


class InputValidation(unittest.TestCase):
    def test_missing_field(self):
        self.assertEqual(run({"num_heads": 1}),
                         {"valid": False, "error": "INVALID_FIXTURE"})

    def test_non_dict_document(self):
        for doc in (None, [], "fixture", 42, True):
            self.assertEqual(run(doc)["error"], "INVALID_FIXTURE")

    def test_invalid_budget(self):
        for changes in (
            {"sink_size": -1},
            {"hh_size": -2},
            {"recent_size": -1},
            {"sink_size": 0, "hh_size": 0, "recent_size": 0},
            {"sink_size": "1"},
            {"hh_size": 1.5},
            {"budget": 99},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(run(minimal_doc(**changes))["error"],
                                 "INVALID_BUDGET")

    def test_head_mismatch(self):
        bad = [
            minimal_doc(num_heads=3, num_kv_heads=2),   # not divisible
            minimal_doc(num_heads=1, num_kv_heads=2),   # more kv than q heads
            minimal_doc(num_heads=0, num_kv_heads=1),
            minimal_doc(num_heads=2, num_kv_heads=0),
            minimal_doc(num_heads=2, num_kv_heads=1,
                        steps=[{"attn": [[1.0]]}]),     # one row for two heads
        ]
        for doc in bad:
            with self.subTest(doc=doc):
                self.assertEqual(run(doc)["error"], "HEAD_MISMATCH")

    def test_attn_not_normalized(self):
        docs = [
            minimal_doc(steps=[{"attn": [[0.5]]}]),                       # sum 0.5 at t=0
            minimal_doc(steps=[{"attn": [[1.0]]},
                               {"attn": [[0.5, 0.4]]}]),                  # sum 0.9 at t=1
            minimal_doc(steps=[{"attn": [[-1.0]]}]),                      # negative entry
            minimal_doc(steps=[{"attn": [[float("nan")]]}]),              # non-finite
            minimal_doc(steps=[{"attn": [[1.0]]},
                               {"attn": [[-0.1, 1.1]]}]),                 # negative at t=1
        ]
        for doc in docs:
            with self.subTest(doc=doc):
                self.assertEqual(run(doc)["error"], "ATTN_NOT_NORMALIZED")

    def test_normalization_tolerance(self):
        # 0.1 + 0.2 + 0.3 + 0.4 differs from 1 by ~2e-16, inside 1e-6.
        doc = minimal_doc(steps=[
            {"attn": [[1.0]]},
            {"attn": [[0.5, 0.5]]},
            {"attn": [[0.3, 0.3, 0.4]]},
            {"attn": [[0.1, 0.2, 0.3, 0.4]]},
        ])
        self.assertTrue(run(doc)["valid"])

    def test_seq_out_of_range(self):
        docs = [
            minimal_doc(steps=[{"attn": [[1.0]]},
                               {"attn": [[0.333, 0.333, 0.334]]}]),  # len 3 at t=1
            minimal_doc(steps=[{"attn": [[1.0]]},
                               {"attn": [[1.0]]}]),                  # len 1 at t=1
        ]
        for doc in docs:
            with self.subTest():
                self.assertEqual(run(doc)["error"], "SEQ_OUT_OF_RANGE")

    def test_invalid_decay(self):
        for decay in (0, -0.5, 1.01, 2, "0.5", True, float("inf")):
            with self.subTest(decay=decay):
                self.assertEqual(run(minimal_doc(decay=decay))["error"],
                                 "INVALID_DECAY")

    def test_decay_boundary_values(self):
        for decay in (1, 0.0001, 0.5):
            self.assertTrue(run(minimal_doc(decay=decay))["valid"])

    def test_bad_optional_enums(self):
        self.assertEqual(run(minimal_doc(aggregate="avg"))["error"],
                         "INVALID_FIXTURE")
        self.assertTrue(run(minimal_doc(rolling_positions=True))["valid"])
        self.assertEqual(run(minimal_doc(rolling_positions="yes"))["error"],
                         "INVALID_FIXTURE")


class ThreeSegmentScheduler(unittest.TestCase):
    def setUp(self):
        self.rep = run(make_fixture())
        self.assertTrue(self.rep["valid"], self.rep)
        self.head = self.rep["steps"]
        self.reported = {s["step"]: s["heads"][0] for s in self.rep["steps"]}

    def test_early_steps_fill_without_eviction(self):
        self.assertEqual(self.reported[0]["retained"], [0])
        self.assertEqual(self.reported[1]["retained"], [0, 1])
        self.assertEqual(self.reported[2]["retained"], [0, 1, 2])
        for t in range(3):
            self.assertEqual(self.reported[t]["evicted"], [])

    def test_sink_hh_recent_partition_drives_eviction(self):
        # t=3: sink {0}, recent {3}, middle {1,2}; score(2) < score(1),
        # so the heavy hitter is position 1 and position 2 is evicted.
        h3 = self.reported[3]
        self.assertEqual(h3["retained"], [0, 1, 3])
        self.assertEqual(h3["evicted"], [2])
        self.assertEqual(h3["retained_mass"], 0.9)
        self.assertEqual(h3["query_pos"], 3)

        # t=4: the recent window rolls to {4}; position 3 becomes middle and
        # loses to the heavier position 1.
        h4 = self.reported[4]
        self.assertEqual(h4["retained"], [0, 1, 4])
        self.assertEqual(h4["evicted"], [3])
        self.assertEqual(h4["retained_mass"], 0.6)
        self.assertEqual(h4["query_pos"], 4)

    def test_final_scores_are_cumulative(self):
        final = self.rep["final"][0]
        self.assertEqual(final["kv_head"], 0)
        self.assertEqual(final["retained"], [0, 1, 4])
        self.assertEqual(final["scores"], [1.95, 1.45, 0.4])

    def test_summary(self):
        self.assertEqual(self.rep["summary"], {
            "steps": 5,
            "budget": 3,
            "evicted_total": 2,
            "mean_retained_mass": 0.9,
            "min_retained_mass": 0.6,
        })

    def test_output_shape_and_ordering(self):
        self.assertEqual(set(self.rep), {"valid", "error", "steps", "final", "summary"})
        for step in self.rep["steps"]:
            self.assertEqual(set(step), {"step", "heads"})
            self.assertEqual([h["kv_head"] for h in step["heads"]],
                             sorted(h["kv_head"] for h in step["heads"]))
            for head in step["heads"]:
                self.assertEqual(set(head),
                                 {"kv_head", "retained", "evicted",
                                  "retained_mass", "query_pos"})
                self.assertEqual(head["retained"], sorted(head["retained"]))
                self.assertEqual(head["evicted"], sorted(head["evicted"]))
                self.assertTrue(set(head["evicted"]).isdisjoint(head["retained"]))
                self.assertLessEqual(len(head["retained"]), 3)
                self.assertGreaterEqual(head["retained_mass"], 0.0)
                self.assertLessEqual(head["retained_mass"], 1.0)
        for item in self.rep["final"]:
            self.assertEqual(set(item), {"kv_head", "retained", "scores"})
            self.assertEqual(len(item["scores"]), len(item["retained"]))
        self.assertEqual(set(self.rep["summary"]),
                         {"steps", "budget", "evicted_total",
                          "mean_retained_mass", "min_retained_mass"})


class DecayAndAggregation(unittest.TestCase):
    decay_rows = [
        {"attn": [[1.0]]},
        {"attn": [[0.25, 0.75]]},
        {"attn": [[0.5, 0.25, 0.25]]},
    ]

    def test_decay_recurrence(self):
        decayed = run(make_fixture(num_heads=1, num_kv_heads=1,
                                  sink_size=1, hh_size=1, recent_size=1,
                                  decay=0.5, steps=self.decay_rows))
        self.assertTrue(decayed["valid"], decayed)
        self.assertEqual(decayed["final"][0]["retained"], [0, 1, 2])
        self.assertEqual(decayed["final"][0]["scores"], [0.875, 0.625, 0.25])

        plain = run(make_fixture(num_heads=1, num_kv_heads=1,
                                 sink_size=1, hh_size=1, recent_size=1,
                                 decay=1.0, steps=self.decay_rows))
        self.assertEqual(plain["final"][0]["scores"], [1.75, 1.0, 0.25])

    def test_mean_and_sum_agree_on_eviction_and_scale_scores(self):
        rows = [
            {"attn": [[1.0], [1.0]]},
            {"attn": [[0.5, 0.5], [0.5, 0.5]]},
            {"attn": [[0.5, 0.25, 0.25], [0.5, 0.25, 0.25]]},
            {"attn": [[0.2, 0.6, 0.1, 0.1], [0.2, 0.6, 0.1, 0.1]]},
        ]
        mean_rep = run(make_fixture(num_heads=2, num_kv_heads=1,
                                    sink_size=1, hh_size=1, recent_size=1,
                                    aggregate="mean", steps=rows))
        sum_rep = run(make_fixture(num_heads=2, num_kv_heads=1,
                                   sink_size=1, hh_size=1, recent_size=1,
                                   aggregate="sum", steps=rows))
        self.assertTrue(mean_rep["valid"], mean_rep)
        self.assertTrue(sum_rep["valid"], sum_rep)

        for rep in (mean_rep, sum_rep):
            h3 = rep["steps"][3]["heads"][0]
            self.assertEqual(h3["evicted"], [2])
            self.assertEqual(h3["retained"], [0, 1, 3])
            # retained_mass always averages the raw per-head rows.
            self.assertEqual(h3["retained_mass"], 0.9)

        self.assertEqual(mean_rep["final"][0]["scores"], [2.2, 1.35, 0.1])
        self.assertEqual(sum_rep["final"][0]["scores"], [4.4, 2.7, 0.2])

    def test_shared_kv_head_uses_all_group_query_heads(self):
        # Head 0 alone would evict position 1 (its cumulative score there is
        # 0.3 vs 1.5 at position 2); head 1 alone would evict position 2.
        # Averaging the two query heads sharing the single kv head gives
        # score(1)=1.35 > score(2)=0.85, so position 2 is the victim.
        rows = [
            {"attn": [[1.0], [1.0]]},
            {"attn": [[0.9, 0.1], [0.1, 0.9]]},
            {"attn": [[0.1, 0.1, 0.8], [0.1, 0.8, 0.1]]},
            {"attn": [[0.1, 0.1, 0.7, 0.1], [0.1, 0.7, 0.1, 0.1]]},
        ]
        rep = run(make_fixture(num_heads=2, num_kv_heads=1,
                                sink_size=1, hh_size=1, recent_size=1,
                                aggregate="mean", steps=rows))
        self.assertTrue(rep["valid"], rep)
        h3 = rep["steps"][3]["heads"][0]
        self.assertEqual(h3["evicted"], [2])
        self.assertEqual(h3["retained"], [0, 1, 3])
        # Raw row masses on {0,1,3}: head0 = 0.3, head1 = 0.9 -> mean 0.6.
        self.assertEqual(h3["retained_mass"], 0.6)
        self.assertEqual(rep["final"][0]["retained"], [0, 1, 3])
        self.assertEqual(rep["final"][0]["scores"], [1.7, 1.35, 0.1])


class RollingPositions(unittest.TestCase):
    def test_rolling_query_pos_is_cache_index(self):
        rolling = run(make_fixture(rolling_positions=True))
        absolute = run(make_fixture(rolling_positions=False))
        self.assertTrue(rolling["valid"])
        self.assertTrue(absolute["valid"])
        rolling_q = [s["heads"][0]["query_pos"] for s in rolling["steps"]]
        absolute_q = [s["heads"][0]["query_pos"] for s in absolute["steps"]]
        self.assertEqual(absolute_q, [0, 1, 2, 3, 4])
        # After the t=3 eviction the cache is [0,1,3], so query token 3 sits
        # at index 2; likewise token 4 at index 2 in [0,1,4].
        self.assertEqual(rolling_q, [0, 1, 2, 2, 2])
        for step in rolling["steps"]:
            h = step["heads"][0]
            self.assertEqual(h["query_pos"], h["retained"].index(
                step["step"]) if step["step"] in h["retained"] else step["step"])


class StrictFixtureConformance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(STRICT, encoding="utf-8") as fh:
            cls.doc = json.load(fh)
        cls.rep = run(cls.doc)
        cls.proc = run_cli(str(STRICT))
        cls.cli_rep = json.loads(cls.proc.stdout)

    def test_cli_replay_matches_run(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)
        self.assertTrue(self.cli_rep["valid"])
        self.assertEqual(self.cli_rep, self.rep)

    def test_top_level_summary(self):
        self.assertEqual(self.rep["summary"], {
            "steps": 12,
            "budget": 5,
            "evicted_total": 14,
            "mean_retained_mass": 0.780924,
            "min_retained_mass": 0.296875,
        })

    def test_first_eviction_step_both_kv_heads(self):
        by_step = {s["step"]: {h["kv_head"]: h for h in s["heads"]}
                   for s in self.rep["steps"]}
        h0 = by_step[5][0]
        self.assertEqual(h0["retained"], [0, 1, 3, 4, 5])
        self.assertEqual(h0["evicted"], [2])
        self.assertEqual(h0["retained_mass"], 0.914062)
        self.assertEqual(h0["query_pos"], 4)

        h1 = by_step[5][1]
        self.assertEqual(h1["retained"], [0, 2, 3, 4, 5])
        self.assertEqual(h1["evicted"], [1])
        self.assertEqual(h1["retained_mass"], 0.875)
        self.assertEqual(h1["query_pos"], 4)

    def test_final_tables(self):
        self.assertEqual(self.rep["final"], [
            {"kv_head": 0, "retained": [0, 8, 9, 10, 11],
             "scores": [0.209801, 0.171875, 0.193359, 0.097656, 0.03125]},
            {"kv_head": 1, "retained": [0, 6, 9, 10, 11],
             "scores": [0.189163, 0.268555, 0.166016, 0.113281, 0.039062]},
        ])

    def test_segment_invariants_and_rolling_positions(self):
        for step in self.rep["steps"]:
            t = step["step"]
            self.assertEqual([h["kv_head"] for h in step["heads"]], [0, 1])
            for h in step["heads"]:
                retained = h["retained"]
                self.assertLessEqual(len(retained), 5)
                # Attention sink: original position 0 is always kept.
                self.assertIn(0, retained)
                # Recent window of size 2 always covers the newest positions.
                recent_lo = max(0, t - 2 + 1)
                for pos in range(recent_lo, t + 1):
                    self.assertIn(pos, retained)
                # Rolling query position is the cache ordinal of token t.
                self.assertEqual(h["query_pos"], retained.index(t))
                self.assertEqual(h["query_pos"], len(retained) - 1)
                raw_mass = (
                    sum(self.doc["steps"][t]["attn"][h["kv_head"] * 2 + i][p]
                        for i in range(2) for p in retained) / 2
                )
                self.assertEqual(h["retained_mass"], round(raw_mass, 6))


if __name__ == "__main__":
    unittest.main()
