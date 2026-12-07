"""Contract tests for the completed offline review (README output spec)."""
import copy
import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

from expbucket import CaseError, evaluate_case

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
CHECKER = ROOT / "expbucket_check.py"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def evaluate_fixture(name):
    return evaluate_case(load_fixture(name))


class AssignmentReplayTest(unittest.TestCase):
    def test_basic_assignments_match_hash_protocol(self):
        report = evaluate_fixture("basic_expbucket.json")
        self.assertTrue(report["valid"])
        users = [row["user"] for row in report["assignments"]]
        self.assertEqual(users, sorted(users))
        # The single domain covers the whole bucket space under the top salt.
        for row in report["assignments"]:
            self.assertEqual(row["domain"], "main")
            self.assertEqual([a["layer"] for a in row["arms"]],
                             ["dialog", "prompt"])

    def test_strict_multi_domain_and_multi_experiment_replay(self):
        report = evaluate_fixture("strict_expbucket.json")
        by_user = {row["user"]: row for row in report["assignments"]}
        self.assertEqual(len(by_user), 16)
        # Top-salt domain gate routes users into exactly one recorded domain
        # or into the uncovered gap (domain is null, arms empty).
        self.assertEqual(by_user["uid-1002"]["domain"], "dom_prompt")
        self.assertEqual(
            [(a["layer"], a["experiment"], a["arm"])
             for a in by_user["uid-1002"]["arms"]],
            [("L1_template", "tpl_len", "ctl"),
             ("L2_rerank", "rerank_mix", "hybrid")])
        self.assertEqual(by_user["用户-甲"]["domain"], "dom_dialog")
        self.assertEqual(
            [(a["layer"], a["experiment"], a["arm"])
             for a in by_user["用户-甲"]["arms"]],
            [("L3_policy", "clarify_first", "ctl"),
             ("L4_memory", "memory_window", "ctl")])
        for gap_user in ("uid-1003", "uid-1008", "uid-1009"):
            self.assertIsNone(by_user[gap_user]["domain"])
            self.assertEqual(by_user[gap_user]["arms"], [])
        # Arm items are ordered by layer id and every row's users are sorted.
        for row in report["assignments"]:
            layers = [a["layer"] for a in row["arms"]]
            self.assertEqual(layers, sorted(layers))

    def test_replay_is_deterministic(self):
        first = evaluate_fixture("strict_expbucket.json")
        second = evaluate_fixture("strict_expbucket.json")
        self.assertEqual(first["assignments"], second["assignments"])
        self.assertEqual(first["experiments"], second["experiments"])


class ExperimentStatusTest(unittest.TestCase):
    def test_basic_statuses_and_srm(self):
        exps = {e["id"]: e for e in evaluate_fixture("basic_expbucket.json")["experiments"]}
        self.assertEqual([e["id"] for e in evaluate_fixture("basic_expbucket.json")["experiments"]],
                         ["followup", "prompt_style"])
        followup = exps["followup"]
        self.assertEqual(followup["status"], "SRM")
        self.assertEqual(followup["srm"], {
            "users": 10400, "df": 1, "chi2": 15.3846,
            "p_value": 8.8e-05, "mismatch": True})
        prompt = exps["prompt_style"]
        self.assertEqual(prompt["status"], "HALTED")
        self.assertFalse(prompt["srm"]["mismatch"])
        self.assertEqual(prompt["srm"]["chi2"], 0.9901)
        guard = prompt["guardrails"][0]
        self.assertEqual(guard["metric"], "timeout")
        self.assertEqual(guard["arm"], "concise")
        self.assertAlmostEqual(guard["degradation"], 0.470588, places=6)
        self.assertTrue(guard["tripped"])

    def test_strict_status_matrix(self):
        exps = {e["id"]: e for e in evaluate_fixture("strict_expbucket.json")["experiments"]}
        self.assertEqual(
            {e["id"]: e["status"] for e in exps.values()},
            {
                "clarify_first": "HALTED",
                "memory_window": "SRM",
                "rerank_mix": "HALTED",
                "tpl_len": "NO_DATA",
                "tpl_tone": "HALTED",
            })
        # Strong planted SRM on memory_window (2500/2700/4800 vs 1:1:2).
        memory = exps["memory_window"]["srm"]
        self.assertEqual(memory["users"], 10000)
        self.assertEqual(memory["df"], 2)
        self.assertEqual(memory["chi2"], 24.0)
        self.assertTrue(memory["mismatch"])
        self.assertLess(memory["p_value"], 0.001)
        # Guardrail evidence is still reported even though SRM has priority.
        trips = {(g["metric"], g["arm"]): g["tripped"]
                 for g in exps["memory_window"]["guardrails"]}
        self.assertTrue(trips[("timeout", "w8")])
        self.assertFalse(trips[("timeout", "w32")])
        # tpl_tone: resolve (higher-is-better) regresses beyond 5%.
        tone = {(g["metric"], g["arm"]): g for g in exps["tpl_tone"]["guardrails"]}
        self.assertTrue(tone[("resolve", "warm")]["tripped"])
        self.assertAlmostEqual(tone[("resolve", "warm")]["degradation"], 0.101307, places=6)
        self.assertFalse(tone[("timeout", "warm")]["tripped"])
        # Zero control rate with positive arm events still trips.
        complaint = {(g["arm"]): g for g in exps["rerank_mix"]["guardrails"]
                     if g["metric"] == "complaint"}
        self.assertTrue(complaint["bm25"]["tripped"])
        # Zero control rate with positive arm events is infinite relative
        # degradation; the CLI serializes it as Python's Infinity token.
        self.assertTrue(math.isinf(complaint["bm25"]["degradation"]))
        self.assertFalse(complaint["hybrid"]["tripped"])
        # Small-sample borderline handoff guardrail still evaluates on rates.
        clarify = exps["clarify_first"]["guardrails"][0]
        self.assertAlmostEqual(clarify["degradation"], 0.333333, places=6)
        self.assertTrue(clarify["tripped"])
        # tpl_len has no observation at all.
        self.assertIsNone(exps["tpl_len"]["srm"])
        self.assertEqual(exps["tpl_len"]["guardrails"], [])

    def test_healthy_case_is_ok(self):
        doc = load_fixture("basic_expbucket.json")
        doc["srm_alpha"] = 0.0005
        for obs in doc["observations"]:
            if obs["experiment"] == "prompt_style":
                obs["arms"]["concise"]["metrics"]["timeout"] = 100
                obs["arms"]["concise"]["users"] = 5000
        report = evaluate_case(doc)
        prompt = next(e for e in report["experiments"] if e["id"] == "prompt_style")
        self.assertEqual(prompt["status"], "OK")
        self.assertFalse(prompt["srm"]["mismatch"])
        self.assertTrue(all(not g["tripped"] for g in prompt["guardrails"]))


class ValidationTest(unittest.TestCase):
    def test_missing_name_raises(self):
        with self.assertRaises(CaseError):
            evaluate_case({"salt": "s", "domains": [], "users": [],
                           "observations": []})

    def test_overlapping_domain_ranges_rejected(self):
        doc = load_fixture("basic_expbucket.json")
        doc["domains"][0]["range"] = [0, 60]
        doc["domains"].append(copy.deepcopy(doc["domains"][0]))
        doc["domains"][1]["id"] = "second"
        doc["domains"][1]["range"] = [50, 100]
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def test_unknown_observation_experiment_rejected(self):
        doc = load_fixture("basic_expbucket.json")
        doc["observations"][0]["experiment"] = "ghost"
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def test_control_must_match_arm(self):
        doc = load_fixture("basic_expbucket.json")
        doc["domains"][0]["layers"][0]["experiments"][0]["control"] = "nope"
        with self.assertRaises(CaseError):
            evaluate_case(doc)


class CliContractTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(CHECKER), *args],
            cwd=str(ROOT), capture_output=True, text=True)

    def test_cli_envelope_and_exit_zero(self):
        proc = self.run_cli("fixtures/basic_expbucket.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(set(report),
                         {"file", "name", "valid", "error",
                          "assignments", "experiments"})
        self.assertEqual(report["file"], "basic_expbucket.json")
        self.assertTrue(report["valid"])

    def test_cli_multi_file_order_and_reproducibility(self):
        args = ["fixtures/strict_expbucket.json",
                "fixtures/basic_expbucket.json"]
        first = self.run_cli(*args)
        second = self.run_cli(*args)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        reports = json.loads(first.stdout)
        self.assertEqual([r["file"] for r in reports],
                         ["strict_expbucket.json", "basic_expbucket.json"])

    def test_cli_missing_file_is_invalid_report_exit_one(self):
        proc = self.run_cli("fixtures/does_not_exist.json")
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)[0]
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        self.assertIsNone(report["assignments"])
        self.assertIsNone(report["experiments"])

    def test_cli_no_args_exit_two(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
