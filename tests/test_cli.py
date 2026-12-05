"""Tests for the ``makefilex_check.py`` CLI contract."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "makefilex_check", ROOT / "makefilex_check.py"
)
makefilex_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(makefilex_check)  # type: ignore[union-attr]


class TestCliContract(unittest.TestCase):
    def _run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = makefilex_check.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def _write_payload(self, payload: dict) -> Path:
        fd, path = tempfile.mkstemp(
            prefix="cli-", suffix=".json", dir=str(Path(__file__).parent)
        )
        os.close(fd)
        path = Path(path)
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def test_no_args_exits_2_with_usage(self):
        rc, out, err = self._run_main([])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("usage: makefilex_check.py", err)

    def test_valid_fixture_reports_and_exit_0(self):
        path = ROOT / "fixtures" / "basic_makefilex.json"
        rc, out, err = self._run_main([str(path)])
        self.assertEqual(rc, 0, err)
        reports = json.loads(out)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["name"], "basic_makefilex")
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        self.assertEqual(report["results"][0]["op"], "plan")
        self.assertTrue(report["results"][0]["ok"])

    def test_both_fixtures_together(self):
        paths = [
            str(ROOT / "fixtures" / "basic_makefilex.json"),
            str(ROOT / "fixtures" / "strict_makefilex.json"),
        ]
        rc, out, err = self._run_main(paths)
        self.assertEqual(rc, 0, err)
        reports = json.loads(out)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_makefilex", "strict_makefilex"])
        strict = reports[1]["results"][0]
        self.assertEqual([s["target"] for s in strict["steps"]],
                         ["b.o", "build/app", "all"])

    def test_invalid_json_marks_report_invalid_and_exit_1(self):
        path = Path(__file__).parent / "_cli_bad.json"
        path.write_text("{not json", encoding="utf-8")
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        rc, out, err = self._run_main([str(path)])
        self.assertEqual(rc, 1)
        reports = json.loads(out)
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["valid"])
        self.assertIsNotNone(reports[0]["error"])
        self.assertEqual(reports[0]["results"], [])

    def test_schema_violation_marks_report_invalid(self):
        path = self._write_payload({"name": "bad", "operations": []})
        rc, out, err = self._run_main([str(path)])
        self.assertEqual(rc, 1)
        report = json.loads(out)[0]
        self.assertFalse(report["valid"])
        self.assertIn("operations", report["error"])

    def test_unreadable_file_marks_report_invalid(self):
        rc, out, err = self._run_main([str(ROOT / "does_not_exist.json")])
        self.assertEqual(rc, 1)
        report = json.loads(out)[0]
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])

    def test_operation_error_still_report_valid_with_ok_false(self):
        payload = {
            "name": "cycle-case",
            "operations": [{
                "op": "plan",
                "makefile": "a: b\nb: a\n",
                "targets": ["a"],
            }],
        }
        path = self._write_payload(payload)
        rc, out, err = self._run_main([str(path)])
        # Schema is valid; the planning error lives inside results.
        self.assertEqual(rc, 0, err)
        report = json.loads(out)[0]
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        result = report["results"][0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "CYCLIC_DEPENDENCY")
        self.assertEqual(result["variables"], {})
        self.assertEqual(result["steps"], [])

    def test_subprocess_cli_on_fixtures(self):
        proc = subprocess.run(
            [sys.executable, "-B",
             str(ROOT / "makefilex_check.py"),
             str(ROOT / "fixtures" / "basic_makefilex.json"),
             str(ROOT / "fixtures" / "strict_makefilex.json")],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(r["valid"] for r in reports))


if __name__ == "__main__":
    unittest.main()
