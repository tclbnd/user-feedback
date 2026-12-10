import json
import math
import random
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from engine import analyze

RECORD = struct.Struct("<diid")
ROOT = Path(__file__).resolve().parents[1]


def reference_rank_statistic(scores, covariance):
    edges = [[-value for value in row] for row in covariance]
    scores = scores[:]
    statistic = 0.0
    degrees = 0
    group_count = len(scores)
    for i in range(group_count):
        degree = sum(edges[i][j] for j in range(i + 1, group_count))
        if not degree > 0.0 or not math.isfinite(degree):
            continue
        degrees += 1
        statistic += scores[i] * scores[i] / degree
        for j in range(i + 1, group_count):
            share = edges[i][j] / degree
            scores[j] += share * scores[i]
            for k in range(j + 1, group_count):
                edges[j][k] += share * edges[i][k]
    return statistic, degrees


def reference_analysis(rows, times, origin, tau):
    labels = sorted({group for _, _, group, _ in rows})
    index = {group: i for i, group in enumerate(labels)}
    raw_total = sum(weight for _, _, _, weight in rows)
    scale = len(rows) / raw_total
    normalized = [(time, event, group, weight * scale)
                   for time, event, group, weight in rows]

    risk = [0.0] * len(labels)
    for _, _, group, weight in normalized:
        risk[index[group]] += weight

    milestones = [[] for _ in labels]
    greenwood = [0.0] * len(labels)
    log_survival = [0.0] * len(labels)
    scores = [0.0] * len(labels)
    covariance = [[0.0] * len(labels) for _ in labels]

    ordered = sorted(normalized, key=lambda row: (row[0], row[2], -row[1], row[3]))
    pos = 0
    while pos < len(ordered):
        at = ordered[pos][0]
        end = pos
        touched = []
        event_weight = [0.0] * len(labels)
        batch_weight = [0.0] * len(labels)
        while end < len(ordered) and ordered[end][0] == at:
            g = index[ordered[end][2]]
            if batch_weight[g] == 0.0:
                touched.append(g)
            weight = ordered[end][3]
            batch_weight[g] += weight
            if ordered[end][1] == 1:
                event_weight[g] += weight
            end += 1

        risk_total = sum(risk)
        event_total = sum(event_weight[g] for g in touched)
        if event_total > 0.0 and risk_total > 0.0:
            d_use = min(event_total, risk_total)
            remaining = risk_total - d_use
            adjustment = 0.0
            if risk_total > 1.0 and remaining > 0.0:
                adjustment = d_use * remaining / (risk_total - 1.0)
            probabilities = [value / risk_total for value in risk]
            for g in range(len(labels)):
                scores[g] += event_weight[g] - d_use * probabilities[g]
                for h in range(len(labels)):
                    covariance[g][h] += (
                        adjustment * probabilities[g] *
                        ((1.0 if g == h else 0.0) - probabilities[h]))

        for g in touched:
            y = risk[g]
            d = event_weight[g]
            if d > 0.0 and y > 0.0:
                ratio = min(1.0, max(0.0, d / y))
                new_log = -math.inf if ratio >= 1.0 else log_survival[g] + math.log1p(-ratio)
                if y - d > 0.0:
                    greenwood[g] += d / (y * (y - d))
                log_survival[g] = new_log
                milestones[g].append((at, new_log, greenwood[g]))
            risk[g] -= batch_weight[g]
        pos = end

    groups = []
    for g, label in enumerate(labels):
        survival_values = []
        log_values = []
        stderr_values = []
        for at in times:
            prior = [milestone for milestone in milestones[g] if milestone[0] <= at]
            if not prior:
                survival, log_value, stderr = 1.0, 0.0, 0.0
            else:
                _, log_value, green = prior[-1]
                survival = 0.0 if not math.isfinite(log_value) else math.exp(log_value)
                survival = min(1.0, max(0.0, survival))
                stderr = survival * math.sqrt(max(0.0, green))
            survival_values.append(survival)
            log_values.append(None if survival == 0.0 else log_value)
            stderr_values.append(stderr)

        area = 0.0
        current_time = origin
        prior_origin = [m for m in milestones[g] if m[0] <= origin]
        current_survival = 1.0 if not prior_origin else math.exp(prior_origin[-1][1])
        current_survival = min(1.0, max(0.0, current_survival))
        for at, log_value, _ in milestones[g]:
            if at >= tau:
                break
            if at <= current_time:
                continue
            area += (at - current_time) * current_survival
            current_time = at
            current_survival = min(1.0, max(0.0, math.exp(log_value)))
        area += max(0.0, tau - current_time) * current_survival

        groups.append({
            "group": label,
            "survival": survival_values,
            "log_survival": log_values,
            "stderr": stderr_values,
            "rmst": area,
        })

    chi2, df = reference_rank_statistic(scores, covariance)
    return {"groups": groups, "logrank": {"chi2": chi2, "df": df}}


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "study.bin"

    def write_rows(self, rows, path=None):
        target = path or self.path
        target.write_bytes(b"".join(RECORD.pack(*row) for row in rows))
        return target

    def assert_result_close(self, expected, actual, places=10, compare_rmst=True):
        self.assertEqual(expected["ok"], actual["ok"])
        self.assertEqual(expected["rows"], actual["rows"])
        self.assertEqual(
            [group["group"] for group in expected["groups"]],
            [group["group"] for group in actual["groups"]],
        )
        self.assertEqual(expected["logrank"]["df"], actual["logrank"]["df"])
        self.assertAlmostEqual(
            expected["logrank"]["chi2"], actual["logrank"]["chi2"], places=places)

        for expected_group, actual_group in zip(expected["groups"], actual["groups"]):
            for key in ("survival", "log_survival", "stderr"):
                self.assertEqual(len(expected_group[key]), len(actual_group[key]))
                for expected_value, actual_value in zip(
                        expected_group[key], actual_group[key]):
                    if expected_value is None or actual_value is None:
                        self.assertIsNone(expected_value)
                        self.assertIsNone(actual_value)
                    else:
                        self.assertAlmostEqual(expected_value, actual_value, places=places)
            if compare_rmst:
                self.assertAlmostEqual(
                    expected_group["rmst"], actual_group["rmst"], places=places)

        json.dumps(actual, allow_nan=False)

    def test_origin_controls_rmst_interval(self):
        rows = [(2.0, 1, 0, 1.0), (3.0, 0, 0, 1.0)]
        self.write_rows(rows)

        before_event_start = analyze(self.path, [2.0], 1.0, 4.0, 1)
        at_event_start = analyze(self.path, [2.0], 2.0, 4.0, 1)

        self.assertAlmostEqual(
            before_event_start["groups"][0]["rmst"], 2.0, places=12)
        self.assertAlmostEqual(
            at_event_start["groups"][0]["rmst"], 1.0, places=12)
        self.assertAlmostEqual(
            before_event_start["groups"][0]["survival"][0], 0.5, places=12)
        self.assertAlmostEqual(
            at_event_start["groups"][0]["survival"][0], 0.5, places=12)

    def test_time_units_offset_and_monotone_transform(self):
        rows = [
            (0.5, 1, 0, 1.0),
            (1.0, 0, 0, 1.0),
            (1.0, 1, 1, 2.0),
            (2.0, 1, 0, 1.0),
            (2.5, 0, 1, 1.0),
            (3.0, 1, 1, 1.0),
            (4.0, 0, 0, 2.0),
        ]
        times = [0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0]
        self.write_rows(rows)
        base = analyze(self.path, times, 0.0, 4.0, 1)

        unit_scale = 24.0
        unit_path = self.write_rows(
            [(time * unit_scale, event, group, weight)
             for time, event, group, weight in rows],
            Path(self.folder.name) / "hours.bin")
        unit_result = analyze(
            unit_path, [time * unit_scale for time in times],
            0.0, 4.0 * unit_scale, 1)
        self.assert_result_close(base, unit_result, places=10, compare_rmst=False)
        for base_group, unit_group in zip(base["groups"], unit_result["groups"]):
            self.assertAlmostEqual(
                unit_group["rmst"], base_group["rmst"] * unit_scale, places=8)

        offset = 100.0
        offset_path = self.write_rows(
            [(time + offset, event, group, weight)
             for time, event, group, weight in rows],
            Path(self.folder.name) / "offset.bin")
        offset_result = analyze(
            offset_path, [time + offset for time in times],
            offset, 4.0 + offset, 1)
        self.assert_result_close(base, offset_result, places=9)
        for base_group, offset_group in zip(base["groups"], offset_result["groups"]):
            self.assertAlmostEqual(
                offset_group["rmst"], base_group["rmst"], places=8)

        square_path = self.write_rows(
            [(time * time, event, group, weight)
             for time, event, group, weight in rows],
            Path(self.folder.name) / "square.bin")
        square_result = analyze(
            square_path, [time * time for time in times],
            0.0, 16.0, 1)
        self.assert_result_close(base, square_result, places=10, compare_rmst=False)
        for group in square_result["groups"]:
            self.assertTrue(math.isfinite(group["rmst"]))
            self.assertGreaterEqual(group["rmst"], 0.0)

    def test_global_weight_scale_is_normalized_away(self):
        rows = [
            (0.5, 1, 0, 1.0),
            (1.0, 0, 0, 1.0),
            (1.0, 1, 1, 2.0),
            (2.0, 1, 0, 1.0),
            (2.5, 0, 1, 1.0),
            (3.0, 1, 1, 1.0),
            (4.0, 0, 0, 2.0),
        ]
        times = [0.0, 1.0, 2.0, 3.0, 4.0]
        self.write_rows(rows)
        base = analyze(self.path, times, 0.0, 4.0, 1)

        for scale in (0.25, 2.0, 128.0):
            scaled_path = self.write_rows(
                [(time, event, group, weight * scale)
                 for time, event, group, weight in rows],
                Path(self.folder.name) / f"weights-{scale}.bin")
            scaled = analyze(scaled_path, times, 0.0, 4.0, 1)
            self.assert_result_close(base, scaled, places=9)

    def test_tied_records_are_order_independent(self):
        rng = random.Random(20261210)
        rows = []
        for time in (1.0, 2.0, 3.0):
            for index in range(180):
                group = index % 5
                event = 1 if rng.random() < 0.62 else 0
                weight = 0.5 + rng.random() * 1.5
                rows.append((time, event, group, weight))
        times = [0.0, 1.0, 2.0, 3.0]

        self.write_rows(rows)
        reference = analyze(self.path, times, 0.0, 3.0, 1)

        for seed in (1, 2, 3, 4):
            shuffled = rows.copy()
            random.Random(seed).shuffle(shuffled)
            path = self.write_rows(shuffled, Path(self.folder.name) / f"tie-{seed}.bin")
            result = analyze(path, times, 0.0, 3.0, 1)
            self.assert_result_close(reference, result, places=12)

    def test_arbitrary_group_query_counts_and_shard_counts_match(self):
        rng = random.Random(99)
        rows = []
        for _ in range(120):
            time = rng.randrange(1, 100) * 0.25
            group = rng.randrange(5)
            event = int(rng.random() < 0.7)
            weight = 0.5 + rng.randrange(8) / 8.0
            rows.append((time, event, group, weight))
        times = [float(index) for index in range(17)]

        self.write_rows(rows)
        reference = analyze(self.path, times, 0.0, 25.0, 1)
        self.assertTrue(reference["ok"])
        self.assertEqual(len(reference["groups"]), 5)
        self.assertEqual(len(reference["groups"][0]["survival"]), 17)

        for shards in (2, 8, 64, 1000):
            result = analyze(self.path, times, 0.0, 25.0, shards)
            self.assert_result_close(reference, result, places=12)

    def test_matches_independent_reference_on_random_data(self):
        rng = random.Random(314159)
        rows = []
        for _ in range(300):
            rows.append((
                round(rng.random() * 20.0, 3),
                int(rng.random() < 0.72),
                rng.randrange(4),
                0.8 + rng.random() * 0.4,
            ))
        times = [round(value, 3) for value in (0, 1, 2, 5, 10)]
        self.write_rows(rows)
        actual = analyze(self.path, times, 0.0, 20.0, 3)
        expected = reference_analysis(rows, times, 0.0, 20.0)

        def assert_close(actual_value, expected_value):
            self.assertTrue(
                math.isclose(actual_value, expected_value,
                             rel_tol=1e-10, abs_tol=1e-12),
                (actual_value, expected_value))

        self.assertEqual([g["group"] for g in actual["groups"]],
                         [g["group"] for g in expected["groups"]])
        self.assertEqual(actual["logrank"]["df"], expected["logrank"]["df"])
        assert_close(actual["logrank"]["chi2"], expected["logrank"]["chi2"])
        for actual_group, expected_group in zip(actual["groups"], expected["groups"]):
            for key in ("survival", "stderr"):
                for actual_value, expected_value in zip(
                        actual_group[key], expected_group[key]):
                    assert_close(actual_value, expected_value)
            assert_close(actual_group["rmst"], expected_group["rmst"])
            for actual_log, expected_log in zip(
                    actual_group["log_survival"], expected_group["log_survival"]):
                if expected_log is None:
                    self.assertIsNone(actual_log)
                else:
                    assert_close(actual_log, expected_log)

    def test_extreme_ties_and_large_cohort_have_finite_outputs(self):
        tied_rows = [(1.0, 1, 0, 1.0) for _ in range(999)]
        tied_rows.append((1.0, 0, 0, 1.0))
        self.write_rows(tied_rows)
        tied = analyze(self.path, [1.0], 0.0, 1.0, 1)
        self.assertTrue(tied["ok"])
        survival = tied["groups"][0]["survival"][0]
        stderr = tied["groups"][0]["stderr"][0]
        self.assertGreater(survival, 0.0)
        self.assertLess(survival, 1.0)
        self.assertTrue(math.isfinite(stderr))
        self.assertGreaterEqual(stderr, 0.0)
        json.dumps(tied, allow_nan=False)

        rng = random.Random(7)
        rows = []
        for index in range(20000):
            time = rng.random() * 1000.0 + index * 0.001
            rows.append((
                time,
                int(rng.random() < 0.75),
                rng.randrange(8),
                0.25 + rng.random() * 3.0,
            ))
        path = self.write_rows(rows, Path(self.folder.name) / "large.bin")
        result = analyze(path, [0.0, 100.0, 500.0, 1000.0], 0.0, 1000.0, 4)
        self.assertTrue(result["ok"])
        for group in result["groups"]:
            for survival, stderr in zip(group["survival"], group["stderr"]):
                self.assertTrue(math.isfinite(survival))
                self.assertTrue(math.isfinite(stderr))
                self.assertGreaterEqual(survival, 0.0)
                self.assertLessEqual(survival, 1.0)
                self.assertGreaterEqual(stderr, 0.0)
            self.assertTrue(math.isfinite(group["rmst"]))
        self.assertGreaterEqual(result["logrank"]["chi2"], 0.0)
        json.dumps(result, allow_nan=False)

    def test_cli_accepts_more_than_old_limits_and_emits_strict_json(self):
        rows = [(float(time), int(time % 2), time % 6, 1.0)
                for time in range(1, 31)]
        self.write_rows(rows)
        spec = Path(self.folder.name) / "many.json"
        spec.write_text(json.dumps({
            "path": self.path.name,
            "times": list(range(17)),
            "tau": 30,
            "shards": 8,
        }), encoding="utf-8")

        process = subprocess.run(
            [sys.executable, "-B", str(ROOT / "survstat.py"), "audit", str(spec)],
            cwd=ROOT, capture_output=True, text=True, check=True)
        result = json.loads(process.stdout)
        self.assertTrue(result["ok"], process.stdout)
        self.assertEqual(len(result["groups"]), 6)
        self.assertEqual(len(result["times"]), 17)
        self.assertNotIn("NaN", process.stdout)


if __name__ == "__main__":
    unittest.main()
