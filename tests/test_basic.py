import json
import random
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from engine import analyze


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "study.bin"

    def write(self, *rows):
        self.path.write_bytes(b"".join(struct.pack("<diid", *row) for row in rows))

    def run_analysis(self, times=(0, 1, 2), tau=2):
        return analyze(self.path, times, 0, tau, 1)

    def test_right_continuous_event_and_area(self):
        self.write((1, 1, 7, 1), (2, 0, 7, 1))
        group = self.run_analysis()["groups"][0]
        self.assertEqual(group["survival"], [1, 0.5, 0.5])
        self.assertAlmostEqual(group["rmst"], 1.5)
        self.assertAlmostEqual(group["stderr"][1], 0.5 / 2**0.5)

    def test_censor_only(self):
        self.write((1, 0, -7, 1), (2, 0, -7, 2))
        result = self.run_analysis()
        self.assertEqual(result["groups"][0]["survival"], [1, 1, 1])
        self.assertEqual(result["logrank"], {"df": 0, "chi2": 0})

    def test_complete_event(self):
        self.write((1, 1, 3, 1))
        group = self.run_analysis()["groups"][0]
        self.assertEqual(group["log_survival"], [0, None, None])
        self.assertEqual(group["stderr"], [0, 0, 0])

    def test_partial_record(self):
        self.path.write_bytes(b"123")
        self.assertEqual(self.run_analysis(), {"ok": False, "error_code": "ERR_DATA"})

    def test_cli_relative_path_and_groups(self):
        self.write((1, 1, 7, 1), (2, 0, -9, 1))
        spec = self.path.with_name("task.json")
        spec.write_text(json.dumps({"path": self.path.name, "times": [2, 1, 2], "tau": 2}))
        process = subprocess.run([sys.executable, "-B", "survstat.py", "audit", str(spec)],
                                 check=True, capture_output=True, text=True)
        result = json.loads(process.stdout)
        self.assertEqual(result["times"], [2, 1, 2])
        self.assertEqual([group["group"] for group in result["groups"]], [-9, 7])
        self.assertEqual(result["logrank"]["chi2"], 1)

    def test_more_than_four_groups_and_sixteen_queries(self):
        rows = []
        for group in range(6):
            for time in range(1, 21):
                rows.append((float(time), (time + group) % 2, -10 + group,
                             1.0 + 0.1 * group))
        self.write(*rows)
        times = list(range(25))
        result = analyze(self.path, times, 0.0, 24.0, 1)
        self.assertTrue(result["ok"], result)
        self.assertEqual([group["group"] for group in result["groups"]],
                         [-10, -9, -8, -7, -6, -5])
        self.assertEqual(len(result["groups"][0]["survival"]), len(times))
        self.assertGreater(result["logrank"]["df"], 0)
        json.dumps(result, allow_nan=False)

    def test_shards_and_input_order_are_canonical(self):
        rows = []
        for time in (10.0, 10.0, 10.0, 11.0, 12.0):
            for group in (-2, 0, 3):
                for event in (0, 1):
                    weight = 0.5 + 0.25 * ((int(time) + group + event) % 3)
                    rows.append((time, event, group, weight))
        times = [0.0, 10.0, 10.0, 11.0, 12.0, 13.0]
        self.write(*rows)
        baseline = analyze(self.path, times, 0.0, 13.0, 1)
        self.assertTrue(baseline["ok"])

        for shards in (2, 3, 8, 64, 1000):
            with self.subTest(shards=shards):
                self.assertEqual(analyze(self.path, times, 0.0, 13.0, shards),
                                 baseline)

        rng = random.Random(20261209)
        for index in range(4):
            permuted = rows[:]
            rng.shuffle(permuted)
            path = self.path.with_name(f"permuted-{index}.bin")
            path.write_bytes(b"".join(struct.pack("<diid", *row)
                                      for row in permuted))
            with self.subTest(order=index):
                self.assertEqual(analyze(path, times, 0.0, 13.0, 1), baseline)

    def test_global_weight_scale_does_not_change_reports(self):
        rows = [
            (10.0, 1, 0, 1.0), (10.0, 1, 0, 2.0), (10.0, 0, 0, 3.0),
            (10.0, 1, 1, 1.5), (10.0, 0, 1, 0.5), (10.0, 1, 1, 2.5),
            (20.0, 1, 0, 1.0), (20.0, 0, 1, 1.0),
            (30.0, 1, 1, 2.0), (30.0, 0, 0, 1.0),
        ]
        times = [0.0, 10.0, 20.0, 30.0, 40.0]
        self.write(*rows)
        baseline = analyze(self.path, times, 0.0, 40.0, 1)

        for scale in (1e-6, 0.37, 1000.0):
            path = self.path.with_name(f"weights-{scale}.bin")
            path.write_bytes(b"".join(
                struct.pack("<diid", time, event, group, weight * scale)
                for time, event, group, weight in rows))
            scaled = analyze(path, times, 0.0, 40.0, 1)
            self.assertTrue(scaled["ok"])
            self.assertAlmostEqual(scaled["logrank"]["chi2"],
                                   baseline["logrank"]["chi2"], places=10)
            for base_group, scaled_group in zip(baseline["groups"],
                                                 scaled["groups"]):
                self.assertEqual(base_group["group"], scaled_group["group"])
                for a, b in zip(base_group["survival"],
                                 scaled_group["survival"]):
                    self.assertAlmostEqual(a, b, places=10)
                for a, b in zip(base_group["stderr"],
                                 scaled_group["stderr"]):
                    self.assertAlmostEqual(a, b, places=10)
                self.assertAlmostEqual(base_group["rmst"],
                                       scaled_group["rmst"], places=10)

    def test_affine_and_nonlinear_time_transforms(self):
        rows = [
            (1.0, 1, 7, 1.0), (1.0, 1, 7, 2.0), (1.0, 0, 7, 3.0),
            (2.0, 1, -9, 1.0), (2.0, 0, 7, 1.0), (3.0, 1, -9, 2.0),
            (4.0, 0, -9, 1.0), (4.0, 1, 7, 1.0),
        ]
        times = [0.0, 1.0, 2.0, 3.0, 4.0]
        self.write(*rows)
        baseline = analyze(self.path, times, 0.0, 4.0, 1)

        slope, offset = 3.0, 5.0
        affine_path = self.path.with_name("affine.bin")
        affine_rows = [(slope * time + offset, event, group, weight)
                      for time, event, group, weight in rows]
        affine_path.write_bytes(b"".join(struct.pack("<diid", *row)
                                         for row in affine_rows))
        affine_times = [slope * value + offset for value in times]
        affine = analyze(affine_path, affine_times, offset,
                          slope * 4.0 + offset, 1)
        self.assertTrue(affine["ok"])
        self.assertAlmostEqual(affine["logrank"]["chi2"],
                               baseline["logrank"]["chi2"], places=10)
        for base_group, transformed_group in zip(baseline["groups"],
                                                 affine["groups"]):
            self.assertEqual(base_group["group"], transformed_group["group"])
            for a, b in zip(base_group["survival"],
                            transformed_group["survival"]):
                self.assertAlmostEqual(a, b, places=10)
            for a, b in zip(base_group["stderr"],
                            transformed_group["stderr"]):
                self.assertAlmostEqual(a, b, places=10)
            self.assertAlmostEqual(transformed_group["rmst"],
                                   base_group["rmst"] * slope, places=9)

        square_path = self.path.with_name("square.bin")
        square_rows = [(time * time, event, group, weight)
                       for time, event, group, weight in rows]
        square_path.write_bytes(b"".join(struct.pack("<diid", *row)
                                         for row in square_rows))
        square = analyze(square_path, [value * value for value in times],
                         0.0, 16.0, 1)
        self.assertTrue(square["ok"])
        self.assertAlmostEqual(square["logrank"]["chi2"],
                               baseline["logrank"]["chi2"], places=10)
        for base_group, transformed_group in zip(baseline["groups"],
                                                 square["groups"]):
            for a, b in zip(base_group["survival"],
                            transformed_group["survival"]):
                self.assertAlmostEqual(a, b, places=10)


if __name__ == "__main__":
    unittest.main()
