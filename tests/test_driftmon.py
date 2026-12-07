import math
import unittest

from driftmon import DriftmonError, adwin, audit, page_hinkley, psi


class AdwinTests(unittest.TestCase):
    def test_constant_stream_has_no_events(self):
        report = adwin({"samples": [0.25] * 10})
        self.assertEqual(report, {"events": [], "length": 10, "mean": 0.25})

    def test_step_change_is_detected_with_traceable_step(self):
        report = adwin({"samples": [0.0] * 50 + [1.0] * 50})
        self.assertTrue(report["events"])
        for event in report["events"]:
            self.assertGreaterEqual(event["step"], 1)
            self.assertGreaterEqual(event["length"], 1)
            self.assertTrue(0.0 <= event["mean"] <= 1.0)
        self.assertLessEqual(report["events"][-1]["step"], 100)
        # After the change the surviving window must be dominated by ones.
        self.assertGreater(report["mean"], 0.5)

    def test_validation_codes(self):
        cases = [
            ({"algorithm": "adwin", "samples": [1.5]}, "OUT_OF_RANGE"),
            ({"algorithm": "adwin", "samples": [-0.01]}, "OUT_OF_RANGE"),
            ({"algorithm": "adwin", "samples": [float("nan")]}, "NON_FINITE"),
            ({"algorithm": "adwin", "samples": [float("inf")]}, "NON_FINITE"),
            ({"algorithm": "adwin", "samples": []}, "EMPTY_SAMPLE"),
            ({"algorithm": "adwin", "samples": [0.5], "delta": 0}, "BAD_DELTA"),
            ({"algorithm": "adwin", "samples": [0.5], "delta": 1}, "BAD_DELTA"),
        ]
        for fixture, code in cases:
            with self.subTest(fixture=fixture):
                with self.assertRaises(DriftmonError) as caught:
                    audit(fixture)
                self.assertEqual(caught.exception.code, code)


class PageHinkleyTests(unittest.TestCase):
    def setUp(self):
        self.settings = {"threshold": 5.0, "delta_mag": 0.0, "min_samples": 10}

    def test_increase_direction(self):
        fixture = dict(self.settings)
        fixture["samples"] = [0.0] * 40 + [5.0] * 40
        report = page_hinkley(fixture)
        self.assertTrue(report["events"])
        self.assertTrue(all(e["direction"] == "increase" for e in report["events"]))
        self.assertTrue(all(e["step"] >= 10 for e in report["events"]))
        self.assertTrue(all(e["score"] > 5.0 for e in report["events"]))

    def test_decrease_direction(self):
        fixture = dict(self.settings)
        fixture["samples"] = [5.0] * 40 + [0.0] * 40
        fixture["direction"] = "decrease"
        report = page_hinkley(fixture)
        self.assertTrue(report["events"])
        self.assertTrue(all(e["direction"] == "decrease" for e in report["events"]))

    def test_both_directions_with_increase_first(self):
        fixture = dict(self.settings)
        fixture["samples"] = [2.0] * 30 + [8.0] * 30 + [0.0] * 30
        fixture["direction"] = "both"
        report = page_hinkley(fixture)
        directions = [e["direction"] for e in report["events"]]
        self.assertIn("increase", directions)
        self.assertIn("decrease", directions)
        steps = [e["step"] for e in report["events"]]
        self.assertEqual(steps, sorted(steps))
        for earlier, later in zip(report["events"], report["events"][1:]):
            if earlier["step"] == later["step"]:
                self.assertEqual(earlier["direction"], "increase")
                self.assertEqual(later["direction"], "decrease")

    def test_reset_vs_continue_detection(self):
        fixture = dict(self.settings)
        fixture["samples"] = [0.0] * 40 + [5.0] * 40
        reset = page_hinkley(dict(fixture, reset_on_drift=True))
        continued = page_hinkley(dict(fixture, reset_on_drift=False))
        # Reset mode re-accumulates after each alarm and can fire repeatedly;
        # continue mode fires only once for the whole above-threshold excursion.
        self.assertGreater(len(reset["events"]), 1)
        self.assertEqual(len(continued["events"]), 1)
        # Every alarm still points at a global 1-based step of the input series.
        self.assertTrue(all(1 <= e["step"] <= len(fixture["samples"])
                            for e in reset["events"] + continued["events"]))

    def test_continue_mode_rearms_after_statistic_cools_down(self):
        fixture = dict(self.settings)
        # Two separated upward excursions with a calm stretch in between:
        # the statistic falls back under the threshold and re-arms, so both
        # excursions alarm while still mapping back to the original series.
        fixture["samples"] = [0.0] * 20 + [5.0] * 20 + [0.0] * 60 + [5.0] * 20
        fixture["reset_on_drift"] = False
        report = page_hinkley(fixture)
        self.assertGreaterEqual(len(report["events"]), 2)
        self.assertTrue(all(e["direction"] == "increase" for e in report["events"]))
        self.assertLess(report["events"][0]["step"], report["events"][1]["step"])

    def test_validation_codes(self):
        cases = [
            ({"algorithm": "page_hinkley", "samples": [1.0], "threshold": 0},
             "BAD_THRESHOLD"),
            ({"algorithm": "page_hinkley", "samples": [1.0], "delta_mag": -1},
             "BAD_DELTA_MAG"),
            ({"algorithm": "page_hinkley", "samples": [1.0], "min_samples": 0},
             "BAD_MIN_SAMPLES"),
            ({"algorithm": "page_hinkley", "samples": [1.0], "direction": "sideways"},
             "BAD_DIRECTION"),
            ({"algorithm": "page_hinkley", "samples": [float("inf")]}, "NON_FINITE"),
            ({"algorithm": "page_hinkley", "samples": []}, "EMPTY_SAMPLE"),
        ]
        for fixture, code in cases:
            with self.subTest(fixture=fixture):
                with self.assertRaises(DriftmonError) as caught:
                    audit(fixture)
                self.assertEqual(caught.exception.code, code)


class PsiTests(unittest.TestCase):
    def test_identical_distribution_is_stable(self):
        values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
        report = psi({"baseline": values, "current": list(values), "bins": 3})
        self.assertEqual(report["value"], 0.0)
        self.assertEqual(report["band"], "stable")
        self.assertEqual(sum(report["baseline_counts"]), len(values))
        self.assertEqual(sum(report["current_counts"]), len(values))

    def test_explicit_edges_left_closed_right_open(self):
        report = psi({
            "baseline": [10, 20, 30, 40],
            "current": [15, 20, 45, 80],
            "edges": [20, 40],
            "epsilon": 0.001,
        })
        self.assertEqual(report["edges"], [20.0, 40.0])
        self.assertEqual(report["baseline_counts"], [1, 2, 1])
        self.assertEqual(report["current_counts"], [1, 1, 2])
        self.assertEqual(len(report["contributions"]), 3)
        self.assertAlmostEqual(report["value"], sum(report["contributions"]))
        self.assertEqual(report["band"], "significant")

    def test_quantile_edges_are_type7_and_band_ladder(self):
        baseline = list(range(10))
        current = list(range(10))
        report = psi({"baseline": baseline, "current": current, "bins": 5})
        # Type-7 cut points at positions 1.8, 3.6, 5.4, 7.2.
        self.assertEqual(report["edges"], [1.8, 3.6, 5.4, 7.2])
        self.assertEqual(report["baseline_counts"], [2, 2, 2, 2, 2])
        moderate = psi({
            "baseline": [0] * 10 + [1] * 10,
            "current": [0] * 6 + [1] * 14,
            "edges": [0.5],
            "epsilon": 0.01,
        })
        self.assertGreaterEqual(moderate["value"], 0.1)
        self.assertLess(moderate["value"], 0.25)
        self.assertEqual(moderate["band"], "moderate")

    def test_zero_bins_use_epsilon_but_keep_denominators(self):
        report = psi({
            "baseline": [0, 0, 1, 1],
            "current": [1, 1, 1, 1],
            "edges": [0.5],
            "epsilon": 0.01,
        })
        self.assertEqual(report["baseline_counts"], [2, 2])
        self.assertEqual(report["current_counts"], [0, 4])
        # Smoothed empty-bin proportion is exactly epsilon (denominator stays 4).
        self.assertAlmostEqual(report["contributions"][0],
                               (0.01 - 0.5) * math.log(0.01 / 0.5))

    def test_validation_codes(self):
        cases = [
            ({"baseline": [], "current": [1.0]}, "EMPTY_SAMPLE"),
            ({"baseline": [float("nan")], "current": [1.0]}, "NON_FINITE"),
            ({"baseline": [1.0], "current": [1.0], "bins": 0}, "BAD_BINS"),
            ({"baseline": [1.0], "current": [1.0], "epsilon": 0.0}, "BAD_EPSILON"),
            ({"baseline": [1.0], "current": [1.0], "edges": [2, 1]}, "BAD_FIXTURE"),
        ]
        for fixture, code in cases:
            with self.subTest(fixture=fixture):
                with self.assertRaises(DriftmonError) as caught:
                    psi(fixture)
                self.assertEqual(caught.exception.code, code)


class DispatchTests(unittest.TestCase):
    def test_unknown_algorithm(self):
        with self.assertRaises(DriftmonError) as caught:
            audit({"algorithm": "nope", "samples": [1.0]})
        self.assertEqual(caught.exception.code, "BAD_ALGORITHM")

    def test_non_dict_fixture(self):
        with self.assertRaises(DriftmonError) as caught:
            audit([1, 2, 3])
        self.assertEqual(caught.exception.code, "BAD_FIXTURE")

    def test_csi_rejects_empty_features(self):
        with self.assertRaises(DriftmonError) as caught:
            audit({"algorithm": "csi", "features": {}})
        self.assertEqual(caught.exception.code, "BAD_FIXTURE")


if __name__ == "__main__":
    unittest.main()
