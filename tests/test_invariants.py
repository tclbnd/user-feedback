import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "driftguard.py"
sys.path.insert(0, str(ROOT / "src"))

from driftguard import Engine, Summary, ks_critical, ks_two_sample, run_bench  # noqa: E402


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-B", str(BIN), *args],
        cwd=str(ROOT), capture_output=True, text=True,
    )


def write_jsonl(directory, name, lines):
    p = Path(directory) / name
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return p


CONFIG = {"op": "config", "window_ms": 10000, "allowed_lateness_ms": 2000,
          "drift_alpha": 0.05}


class TestNumericalStability(unittest.TestCase):
    def test_large_offset_variance_and_mean(self):
        # 1e9 + N(0, 1): naive sum_x2/n - mean^2 collapses; Welford must not.
        eng = Engine(10 ** 12, 0.0, 0.05)
        n = 50_000
        vals = []
        s = 1234567
        for _ in range(n):
            s = (s * 1103515245 + 12345) & 0x7FFFFFFF
            u1 = s / 0x7FFFFFFF
            s = (s * 1103515245 + 12345) & 0x7FFFFFFF
            u2 = s / 0x7FFFFFFF
            z = math.sqrt(-2.0 * math.log(max(u1, 1e-12))) * math.cos(2 * math.pi * u2)
            v = 1e9 + z
            vals.append(v)
            eng.push({"op": "obs", "stream": "current", "ts": len(vals), "value": v})
        eng.finalize()
        d = eng.active.to_dict()
        self.assertGreaterEqual(d["variance"], 0.0)
        self.assertAlmostEqual(d["variance"], 1.0, delta=0.05)
        self.assertAlmostEqual(d["mean"], 1e9, delta=0.05)

    def test_welford_matches_reference_variance(self):
        vals = [1e9 + x * 0.37 for x in range(2000)]
        sm = Summary()
        for v in vals:
            sm.add(v)
        mean_ref = sum(vals) / len(vals)
        var_ref = sum((x - mean_ref) ** 2 for x in vals) / (len(vals) - 1)
        self.assertAlmostEqual(sm.mean, mean_ref, delta=1e-4)
        # Relative tolerance: at a 1e9 baseline an absolute 1e-8 variance
        # tolerance is below floating-point representability.
        self.assertLessEqual(
            abs(sm.variance - var_ref), 1e-10 * max(1.0, abs(var_ref)) * 1e6)
        self.assertGreaterEqual(sm.variance, 0.0)

    def test_tiny_samples_variance_zero(self):
        sm = Summary()
        self.assertEqual(sm.variance, 0.0)
        sm.add(42.0)
        self.assertEqual(sm.variance, 0.0)


class TestShardMerge(unittest.TestCase):
    def test_merge_lossless_moments_and_samples(self):
        vals = [((i * 7919) % 1009) / 13.0 - 40.0 for i in range(5000)]
        full = Summary()
        parts = [Summary(), Summary(), Summary()]
        for i, v in enumerate(vals):
            full.add(v)
            parts[i % 3].add(v)
        merged = Summary.merge(Summary.merge(parts[0], parts[1]), parts[2])
        self.assertEqual(merged.count, full.count)
        self.assertAlmostEqual(merged.mean, full.mean, delta=1e-10)
        self.assertAlmostEqual(merged.variance, full.variance, delta=1e-8)
        self.assertEqual(merged.min_v, full.min_v)
        self.assertEqual(merged.max_v, full.max_v)
        self.assertEqual(sorted(merged.samples), sorted(full.samples))
        q = merged.quantiles()
        self.assertLessEqual(q["min"], q["p50"])
        self.assertLessEqual(q["p50"], q["p95"])
        self.assertLessEqual(q["p95"], q["p99"])
        self.assertLessEqual(q["p99"], q["max"])

    def test_skewed_two_node_quantile_rank_bound(self):
        # node A only large values, node B only small values: the original
        # average-of-quantiles merge violated monotonicity badly.
        sm_a, sm_b, allv = Summary(), Summary(), []
        for i in range(3000):
            lo = (i % 50) * 0.1
            hi = 900.0 + (i % 71)
            sm_b.add(lo)
            sm_a.add(hi)
            allv.extend((lo, hi))
        merged = Summary.merge(sm_a, sm_b)
        sall = sorted(allv)
        q = merged.quantiles()
        self.assertTrue(q["min"] <= q["p50"] <= q["p95"] <= q["p99"] <= q["max"])
        n = len(sall)
        for target, est in ((0.5, q["p50"]), (0.95, q["p95"]), (0.99, q["p99"])):
            rank = 0
            while rank < n and sall[rank] < est:
                rank += 1
            self.assertLessEqual(abs(rank / n - target), 0.015)

    def test_merge_cli_matches_single_stream(self):
        with tempfile.TemporaryDirectory() as td:
            lines_a = [dict(CONFIG)]
            lines_b = [dict(CONFIG)]
            allv = []
            for i in range(400):
                v = ((i * 3571) % 997) / 11.0
                rec = {"op": "obs", "stream": "current", "ts": 1000 + i,
                       "value": v}
                (lines_a if i % 2 == 0 else lines_b).append(rec)
                allv.append(v)
            pa = write_jsonl(td, "a.jsonl", lines_a)
            pb = write_jsonl(td, "b.jsonl", lines_b)
            r = run_cli("merge", str(pa), str(pb))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            o = json.loads(r.stdout.strip())
            self.assertTrue(o["ok"])
            self.assertEqual(o["count"], 400)
            ref_mean = sum(allv) / len(allv)
            self.assertLessEqual(abs(o["mean"] - ref_mean), 1e-8 * abs(ref_mean))
            self.assertEqual(len(o["checksum"]), 16)


class TestWatermarkAndLateness(unittest.TestCase):
    def test_arrival_time_lateness_isolation(self):
        eng = Engine(100.0, 10.0, 0.05)
        # watermark climbs to 100; ts=80 is late (< 100-10) and must be dropped
        for ts, v in ((10, 1.0), (50, 2.0), (100, 3.0), (80, 4.0)):
            eng.push({"op": "obs", "stream": "current", "ts": ts, "value": v})
        eng.finalize()
        self.assertEqual(eng.dropped_late, 1)
        self.assertEqual(eng.active.count, 3)
        self.assertEqual(eng.expired, 0)

    def test_expired_vs_late_split_and_reconciliation(self):
        with tempfile.TemporaryDirectory() as td:
            lines = [
                dict(CONFIG),
                {"op": "obs", "stream": "current", "ts": 1000, "value": 1.0},
                {"op": "obs", "stream": "current", "ts": 5000, "value": 2.0},
                {"op": "obs", "stream": "current", "ts": 9000, "value": 3.0},
                {"op": "obs", "stream": "current", "ts": 12000, "value": 4.0},
                # ts 10050: not late at arrival (12000-2000=10000) but later
                # outside final window [2000, 12000] => expired
                {"op": "obs", "stream": "current", "ts": 10050, "value": 5.0},
                # ts 9990: over-late at arrival => dropped_late
                {"op": "obs", "stream": "current", "ts": 9990, "value": 6.0},
            ]
            p = write_jsonl(td, "w.jsonl", lines)
            r = run_cli("analyze", str(p))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            o = json.loads(r.stdout.strip())
            self.assertTrue(o["ok"])
            self.assertEqual(o["dropped_late"], 1)
            self.assertEqual(o["expired"], 1)
            self.assertEqual(o["active_count"], 4)
            self.assertEqual(
                o["active_count"] + o["dropped_late"] + o["expired"], 6)

    def test_out_of_order_in_window_accepted(self):
        eng = Engine(1000.0, 500.0, 0.05)
        seq = [(100, 1.0), (300, 2.0), (250, 3.0), (180, 4.0), (600, 5.0)]
        for ts, v in seq:
            eng.push({"op": "obs", "stream": "current", "ts": ts, "value": v})
        eng.finalize()
        self.assertEqual(eng.dropped_late, 0)
        self.assertEqual(eng.active.count, 5)


class TestDriftDetection(unittest.TestCase):
    def _engine_with(self, base, cur):
        eng = Engine(10 ** 12, 0.0, 0.05)
        for i, v in enumerate(base):
            eng.push({"op": "obs", "stream": "baseline", "ts": i, "value": v})
        for i, v in enumerate(cur):
            eng.push({"op": "obs", "stream": "current", "ts": 10 ** 6 + i,
                      "value": v})
        return eng.finalize()

    def test_identical_distribution_silent(self):
        vals = [math.sin(i * 1.7) + (i % 7) * 0.13 for i in range(500)]
        eng = self._engine_with(vals, list(vals))
        self.assertEqual(eng.ks_stat, 0.0)
        self.assertFalse(eng.drift)

    def test_shift_detected_and_critical_value(self):
        base = [(i % 101) * 0.1 for i in range(500)]
        cur = [(i % 101) * 0.1 + 50.0 for i in range(500)]
        eng = self._engine_with(base, cur)
        # Fully separated supports => D reaches 1.0.
        self.assertGreater(eng.ks_stat, 0.9)
        self.assertTrue(eng.drift)
        crit = ks_critical(0.05, 500, 500)
        self.assertGreater(eng.ks_stat, crit)
        # A smaller but real shift still alarms at alpha=0.05.
        eng_small = self._engine_with(base, [x + 1.7 for x in base])
        self.assertTrue(eng_small.drift)
        self.assertGreater(eng_small.ks_stat, ks_critical(0.05, 500, 500))
        self.assertTrue(eng_small.drift)
        # alpha=0.01 critical value is higher; same D is judged against it.
        eng2 = Engine(10 ** 12, 0.0, 0.01)
        for i, v in enumerate(base):
            eng2.push({"op": "obs", "stream": "baseline", "ts": i, "value": v})
        for i, v in enumerate(cur):
            eng2.push({"op": "obs", "stream": "current", "ts": 10 ** 6 + i,
                       "value": v})
        eng2.finalize()
        self.assertAlmostEqual(eng2.ks_stat, eng.ks_stat)
        self.assertGreater(
            ks_critical(0.01, 500, 500), ks_critical(0.05, 500, 500))

    def test_small_samples_no_crash_no_drift(self):
        eng = self._engine_with([1.0, 2.0], [1.5, 2.5])
        self.assertEqual(eng.ks_stat, 0.0)
        self.assertFalse(eng.drift)

    def test_ks_bounds_and_ties(self):
        d = ks_two_sample(sorted([1.0, 1.0, 2.0]), sorted([1.0, 2.0, 2.0]))
        self.assertLessEqual(d, 1.0)
        self.assertEqual(ks_two_sample([], [1.0]), 0.0)


class TestErrorHandling(unittest.TestCase):
    def _lines_file(self, td, lines, name="x.jsonl"):
        return write_jsonl(td, name, lines)

    def test_invalid_cases_return_code_one(self):
        with tempfile.TemporaryDirectory() as td:
            cases = {
                "missing.jsonl": None,
                "noheader.jsonl": [
                    {"op": "obs", "stream": "current", "ts": 1, "value": 1.0}],
                "nan.jsonl": [dict(CONFIG),
                              {"op": "obs", "stream": "current", "ts": 1,
                               "value": float("nan")}],
                "negwin.jsonl": [{"op": "config", "window_ms": -1,
                                  "allowed_lateness_ms": 0,
                                  "drift_alpha": 0.05}],
                "neglate.jsonl": [{"op": "config", "window_ms": 10,
                                   "allowed_lateness_ms": -1,
                                   "drift_alpha": 0.05}],
                "badalpha.jsonl": [{"op": "config", "window_ms": 10,
                                    "allowed_lateness_ms": 0,
                                    "drift_alpha": 1.5}],
                "badjson.jsonl": None,  # written raw below
            }
            for name, payload in cases.items():
                p = Path(td) / name
                if name == "missing.jsonl":
                    pass
                elif name == "badjson.jsonl":
                    p.write_text("{not json", encoding="utf-8")
                else:
                    p.write_text(
                        "\n".join(json.dumps(x) for x in payload),
                        encoding="utf-8")
                r = run_cli("analyze", str(p))
                self.assertEqual(r.returncode, 1, name)
                self.assertEqual(json.loads(r.stdout.strip()),
                                 {"ok": False, "error": "INVALID"})

            good = self._lines_file(
                td, [dict(CONFIG),
                     {"op": "obs", "stream": "current", "ts": 1,
                      "value": 1.0}], "good.jsonl")
            # merge needs >= 2 shards
            r = run_cli("merge", str(good))
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout.strip()),
                             {"ok": False, "error": "INVALID"})
            # unknown subcommand / missing args
            r = run_cli("frobnicate")
            self.assertEqual(r.returncode, 1)
            r = run_cli()
            self.assertEqual(r.returncode, 1)
            # merge with one bad shard
            bad = Path(td) / "badjson.jsonl"
            r = run_cli("merge", str(good), str(bad))
            self.assertEqual(r.returncode, 1)

    def test_duplicate_config_and_unknown_stream_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = write_jsonl(td, "dup.jsonl", [
                dict(CONFIG), dict(CONFIG),
                {"op": "obs", "stream": "current", "ts": 1, "value": 1.0}])
            r = run_cli("analyze", str(p))
            self.assertEqual(r.returncode, 1)
            p2 = write_jsonl(td, "stream.jsonl", [
                dict(CONFIG),
                {"op": "obs", "stream": "weird", "ts": 1, "value": 1.0}])
            r = run_cli("analyze", str(p2))
            self.assertEqual(r.returncode, 1)


class TestBenchContract(unittest.TestCase):
    def test_bench_output_contract(self):
        r = run_cli("bench")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        o = json.loads(r.stdout.strip())
        self.assertTrue(o["ok"])
        self.assertEqual(o["events"], 100000)
        self.assertEqual(o["invariants_passed"], 6)
        self.assertLessEqual(o["max_quantile_rank_err"], 0.015)
        self.assertLessEqual(o["seconds"], 0.45)
        self.assertLessEqual(o["peak_rss_bytes"], 64 * 1024 * 1024)
        self.assertRegex(o["checksum"], r"^[0-9a-f]{16}$")

    def test_bench_deterministic_checksum(self):
        a = run_bench()
        b = run_bench()
        self.assertEqual(a["checksum"], b["checksum"])
        self.assertTrue(a["ok"] and b["ok"])


if __name__ == "__main__":
    unittest.main()
