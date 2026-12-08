"""Baseline CLI and schema tests for stataudit."""
import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "stataudit.py"


def write_stream(path, pairs):
    with open(path, "wb") as handle:
        handle.write(b"SCSTREAM")
        handle.write(struct.pack("<q", len(pairs)))
        for x, w in pairs:
            handle.write(struct.pack("<dd", float(x), float(w)))


def run(*args, cwd=None):
    return subprocess.run(
        [sys.executable, "-B", str(CLI), *[str(a) for a in args]],
        cwd=str(cwd or ROOT), capture_output=True, text=True, timeout=120,
    )


class CliContractTest(unittest.TestCase):
    def test_no_arguments_exits_two(self):
        self.assertEqual(run().returncode, 2)

    def test_unknown_command_exits_two(self):
        self.assertEqual(run("explain").returncode, 2)

    def test_audit_requires_single_spec(self):
        self.assertEqual(run("audit").returncode, 2)

    def test_generated_header_and_size(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "s.bin"
            proc = run("gen", target, "--rows", 1000, "--seed", 5)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["rows"], 1000)
            raw = target.read_bytes()
            self.assertEqual(raw[:8], b"SCSTREAM")
            self.assertEqual(struct.unpack("<q", raw[8:16])[0], 1000)
            self.assertEqual(len(raw), 16 + 1000 * 16)


class AuditTest(unittest.TestCase):
    def audit(self, folder, tasks, code=0):
        spec = Path(folder) / "spec.json"
        spec.write_text(json.dumps({"name": "t", "tasks": tasks}), encoding="utf-8")
        proc = run("audit", spec, cwd=folder)
        self.assertEqual(proc.returncode, code, proc.stderr + proc.stdout)
        return json.loads(proc.stdout)["tasks"] if code in (0, 1) else None

    def test_summary_matches_closed_form(self):
        with tempfile.TemporaryDirectory() as folder:
            values = [1.0, 2.0, 3.0, 4.0, 10.0]
            write_stream(Path(folder) / "a.bin", [(v, 1.0) for v in values])
            task = self.audit(folder, [{"op": "summary", "path": "a.bin"}])[0]
            mean = sum(values) / len(values)
            var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
            self.assertTrue(task["ok"])
            self.assertEqual(task["count"], 5)
            self.assertAlmostEqual(task["weight_sum"], 5.0, places=12)
            self.assertAlmostEqual(task["mean"], mean, places=10)
            self.assertAlmostEqual(task["variance"], var, places=9)

    def test_dist_matches_closed_form(self):
        rows = [[0.5, -0.25, 1.0, 0.0], [-1.0, 0.75, 0.25, -0.5]]
        labels = [2, 1]
        with tempfile.TemporaryDirectory() as folder:
            task = self.audit(folder, [{"op": "dist", "logits": rows, "labels": labels}])[0]
            total = 0.0
            kl = 0.0
            for row, label in zip(rows, labels):
                biggest = max(row)
                denom = sum(math.exp(v - biggest) for v in row)
                logs = [v - biggest - math.log(denom) for v in row]
                total += logs[label]
                kl += sum(math.exp(v) * (v + math.log(len(row))) for v in logs)
            self.assertTrue(task["ok"])
            self.assertEqual((task["rows"], task["classes"]), (2, 4))
            self.assertAlmostEqual(task["log_likelihood"], total, places=10)
            self.assertAlmostEqual(task["cross_entropy"], -total / 2, places=10)
            self.assertAlmostEqual(task["kl_uniform"], kl / 2, places=10)

    def test_drift_is_finite_and_signed(self):
        with tempfile.TemporaryDirectory() as folder:
            write_stream(Path(folder) / "a.bin", [(3.0 + i * 0.5, 1.0 + i % 3) for i in range(40)])
            write_stream(Path(folder) / "b.bin", [(1.0 + i * 0.5, 1.0 + i % 3) for i in range(40)])
            task = self.audit(folder, [{"op": "drift", "path": "a.bin", "baseline": "b.bin"}])[0]
            self.assertTrue(task["ok"])
            self.assertTrue(math.isfinite(task["statistic"]))
            self.assertGreater(task["statistic"], 0.0)
            self.assertGreater(task["robust_scale"], 0.0)

    def test_missing_stream_reports_error_code(self):
        with tempfile.TemporaryDirectory() as folder:
            tasks = self.audit(folder, [{"op": "summary", "path": "nope.bin"}], code=1)
            self.assertEqual(tasks[0], {"op": "summary", "ok": False, "error_code": "BAD_STREAM"})

    def test_bad_spec_exits_two(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = Path(folder) / "spec.json"
            spec.write_text(json.dumps({"name": "t"}), encoding="utf-8")
            proc = run("audit", spec, cwd=folder)
            self.assertEqual(proc.returncode, 2)
            self.assertTrue(proc.stderr.startswith("BAD_SPEC:"))

    def test_label_out_of_range(self):
        with tempfile.TemporaryDirectory() as folder:
            tasks = self.audit(folder, [{"op": "dist", "logits": [[0.1, 0.2]], "labels": [5]}], code=1)
            self.assertFalse(tasks[0]["ok"])
            self.assertEqual(tasks[0]["error_code"], "BAD_LABEL")


if __name__ == "__main__":
    unittest.main()
