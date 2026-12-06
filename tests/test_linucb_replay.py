"""Contract and LinUCB behaviour tests for linucb_check.py."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import linucb_check as lc  # noqa: E402

COMMAND = [sys.executable, "-B", str(ROOT / "linucb_check.py")]
BASIC = ROOT / "fixtures" / "basic_linucb.json"
STRICT = ROOT / "fixtures" / "strict_linucb.json"


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


class StrictHybridFixtureTests(unittest.TestCase):
    """The shipped hybrid fixture exercises delayed, out-of-order feedback."""

    @classmethod
    def setUpClass(cls):
        cls.result = lc.replay(load(STRICT))

    def test_replay_succeeds(self):
        self.assertNotIn("error", self.result, self.result)

    def test_choice_sequence(self):
        decisions = [s for s in self.result["steps"] if "arm_id" in s]
        self.assertEqual(
            [s["decision_id"] for s in decisions], ["r1", "r2", "r3", "r4"]
        )
        self.assertEqual(
            [s["arm_id"] for s in decisions],
            ["north", "south", "north", "north"],
        )

    def test_candidate_scores_are_rounded_and_candidate_scoped(self):
        decisions = [s for s in self.result["steps"] if "arm_id" in s]
        self.assertEqual(decisions[0]["scores"], {"north": 0.89442719})
        self.assertEqual(decisions[1]["scores"], {"south": 0.69282032})
        self.assertEqual(
            decisions[2]["scores"],
            {"north": 1.43508417, "south": 0.79948172},
        )
        self.assertEqual(
            decisions[3]["scores"],
            {"north": 0.18533969, "south": 0.08670182},
        )
        # Single-candidate requests only expose that candidate.
        self.assertEqual(set(decisions[0]["scores"]), {"north"})
        self.assertEqual(set(decisions[1]["scores"]), {"south"})

    def test_cumulative_feedback_statistics_per_step(self):
        steps = self.result["steps"]
        self.assertEqual(
            [(s["decision_id"], s["feedback_count"], s["mean_reward"]) for s in steps],
            [
                ("r1", 0, None),
                ("r2", 0, None),
                ("r2", 1, -0.25),
                ("r1", 2, 0.25),
                ("r3", 2, 0.25),
                ("r3", 3, 0.33333333),
                ("r4", 3, 0.33333333),
            ],
        )
        self.assertEqual(self.result["feedback_count"], 3)
        self.assertEqual(self.result["mean_reward"], 0.33333333)

    def test_cli_matches_api(self):
        proc = subprocess.run(
            [*COMMAND, str(STRICT)], check=True, capture_output=True, text=True
        )
        self.assertEqual(json.loads(proc.stdout), self.result)


class DisjointLinUCBMathTests(unittest.TestCase):
    def test_ridge_update_and_score(self):
        config = {
            "mode": "disjoint", "d": 1, "alpha": 0.5, "lambda": 1,
            "arms": ["a"],
            "events": [
                {"type": "decide", "decision_id": "d1", "eligible_arms": ["a"],
                 "features": {"a": {"x": [2]}}},
                {"type": "feedback", "decision_id": "d1", "reward": 1.0},
                {"type": "decide", "decision_id": "d2", "eligible_arms": ["a"],
                 "features": {"a": {"x": [1]}}},
            ],
        }
        result = lc.replay(config)
        self.assertNotIn("error", result, result)
        # A = 1 + 2*2 = 5, b = 2, theta = 0.4;
        # score = 0.4 + 0.5*sqrt(1/5) = 0.62360679...
        self.assertEqual(result["steps"][2]["scores"], {"a": 0.6236068})

    def test_tie_break_uses_arm_id_order_on_raw_scores(self):
        config = {
            "mode": "disjoint", "d": 1, "alpha": 0.0, "lambda": 1,
            "arms": ["b", "a"],
            "events": [
                {"type": "decide", "decision_id": "t",
                 "eligible_arms": ["b", "a"],
                 "features": {"b": {"x": [1]}, "a": {"x": [1]}}},
            ],
        }
        result = lc.replay(config)
        self.assertEqual(result["steps"][0]["arm_id"], "a")
        self.assertEqual(result["steps"][0]["scores"], {"b": 0.0, "a": 0.0})

    def test_selection_uses_unrounded_scores(self):
        config = {
            "mode": "disjoint", "d": 1, "alpha": 0.5, "lambda": 1,
            "arms": ["a", "b"],
            "events": [
                {"type": "decide", "decision_id": "n",
                 "eligible_arms": ["a", "b"],
                 "features": {"a": {"x": [1]}, "b": {"x": [1.0000000001]}}},
            ],
        }
        result = lc.replay(config)
        self.assertEqual(result["steps"][0]["arm_id"], "b")


class ErrorContractTests(unittest.TestCase):
    def replay(self, config):
        return lc.replay(config)

    def base(self, **changes):
        config = {
            "mode": "disjoint", "d": 2, "alpha": 0.5, "lambda": 1,
            "arms": ["a", "b"],
            "events": [
                {"type": "decide", "decision_id": "e0",
                 "eligible_arms": ["a", "b"],
                 "features": {"a": {"x": [1, 0]}, "b": {"x": [0, 1]}}},
                {"type": "feedback", "decision_id": "e0", "reward": 0.5},
            ],
        }
        config.update(changes)
        return config

    def assert_error(self, config, code, event):
        self.assertEqual(self.replay(config),
                         {"error": {"code": code, "event": event}})

    def test_config_errors_use_null_event(self):
        self.assert_error({}, "BAD_CONFIG", None)
        self.assert_error([], "BAD_CONFIG", None)
        self.assert_error(self.base(mode="bad"), "BAD_CONFIG", None)
        self.assert_error(self.base(d=0), "BAD_CONFIG", None)
        self.assert_error(self.base(d="2"), "BAD_CONFIG", None)
        self.assert_error(self.base(**{"lambda": 0}), "BAD_CONFIG", None)
        self.assert_error(self.base(alpha=-1), "BAD_CONFIG", None)
        self.assert_error(self.base(arms=["a", "a"]), "BAD_CONFIG", None)
        self.assert_error(self.base(events={}), "BAD_CONFIG", None)
        hybrid = self.base(mode="hybrid")
        self.assert_error(hybrid, "BAD_CONFIG", None)
        self.assert_error(self.base(k=2), "BAD_CONFIG", None)

    def test_event_shape_errors(self):
        self.assert_error(self.base(events=["x"]), "BAD_EVENT", 0)
        self.assert_error(
            self.base(events=[{"type": "decide"}]), "BAD_EVENT", 0)
        self.assert_error(
            self.base(events=[{"type": "nope", "decision_id": "d"}]),
            "BAD_EVENT", 0)

    def test_arm_errors(self):
        event = {"type": "decide", "decision_id": "d", "eligible_arms": []}
        self.assert_error(self.base(events=[event]), "BAD_ARMS", 0)
        event = {"type": "decide", "decision_id": "d",
                 "eligible_arms": ["a", "a"],
                 "features": {"a": {"x": [1, 0]}}}
        self.assert_error(self.base(events=[event]), "BAD_ARMS", 0)
        event = {"type": "decide", "decision_id": "d",
                 "eligible_arms": ["zzz"],
                 "features": {"zzz": {"x": [1, 0]}}}
        self.assert_error(self.base(events=[event]), "BAD_ARMS", 0)

    def test_feature_and_dimension_errors(self):
        event = {"type": "decide", "decision_id": "d",
                 "eligible_arms": ["a"], "features": {}}
        self.assert_error(self.base(events=[event]), "BAD_FEATURE", 0)
        event = {"type": "decide", "decision_id": "d",
                 "eligible_arms": ["a"],
                 "features": {"a": {"x": [1]}}}
        self.assert_error(self.base(events=[event]), "BAD_DIMENSION", 0)
        event = {"type": "decide", "decision_id": "d",
                 "eligible_arms": ["a"],
                 "features": {"a": {"x": [1, "y"]}}}
        self.assert_error(self.base(events=[event]), "BAD_FEATURE", 0)
        hybrid = self.base(
            mode="hybrid", k=2,
            events=[{"type": "decide", "decision_id": "d",
                     "eligible_arms": ["a"],
                     "features": {"a": {"x": [1, 0], "z": [1]}}}])
        self.assert_error(hybrid, "BAD_DIMENSION", 0)

    def test_reward_errors(self):
        for reward in ("0.5", True, False, None, float("nan"), float("inf")):
            event = {"type": "feedback", "decision_id": "d", "reward": reward}
            self.assert_error(self.base(events=[event]), "BAD_REWARD", 0)

    def test_unknown_duplicate_expired_ids(self):
        self.assert_error(
            self.base(events=[{"type": "feedback", "decision_id": "ghost",
                               "reward": 1.0}]),
            "UNKNOWN_ID", 0)

        dup = [
            {"type": "decide", "decision_id": "dup", "eligible_arms": ["a"],
             "features": {"a": {"x": [1, 0]}}},
            {"type": "decide", "decision_id": "dup", "eligible_arms": ["b"],
             "features": {"b": {"x": [0, 1]}}},
        ]
        self.assert_error(self.base(events=dup), "DUPLICATE_ID", 1)

        ttl_events = [
            {"type": "decide", "decision_id": "d0", "eligible_arms": ["a"],
             "features": {"a": {"x": [1, 0]}}},
            {"type": "decide", "decision_id": "d1", "eligible_arms": ["b"],
             "features": {"b": {"x": [0, 1]}}},
            {"type": "feedback", "decision_id": "d0", "reward": 0.5},
        ]
        self.assert_error(self.base(events=ttl_events, ttl=1),
                          "EXPIRED_ID", 2)
        # Index difference exactly equal to ttl is still valid.
        self.assertNotIn("error",
                         self.replay(self.base(events=ttl_events, ttl=2)))

    def test_numeric_overflow_is_numeric_error(self):
        config = self.base(
            d=1,
            events=[{"type": "decide", "decision_id": "o",
                     "eligible_arms": ["a"],
                     "features": {"a": {"x": [1e308]}}}])
        self.assert_error(config, "NUMERIC_ERROR", 0)


class CliFixtureTests(unittest.TestCase):
    def test_missing_fixture_is_bad_fixture_envelope(self):
        proc = subprocess.run(
            [*COMMAND, str(ROOT / "fixtures" / "missing.json")],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(
            json.loads(proc.stdout),
            {"error": {"code": "BAD_FIXTURE", "event": None}})

    def test_no_arguments_usage_exit_2(self):
        proc = subprocess.run([*COMMAND], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)

    def test_json_flag_after_positional(self):
        default = subprocess.run([*COMMAND, str(BASIC)],
                                 capture_output=True, text=True, check=True)
        flagged = subprocess.run([*COMMAND, str(BASIC), "--json"],
                                 capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(default.stdout), json.loads(flagged.stdout))


if __name__ == "__main__":
    unittest.main()
