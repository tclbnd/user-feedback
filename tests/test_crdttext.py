import itertools
import json
import subprocess
import sys
import unittest
from pathlib import Path

from crdttext import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parents[1]
FIXTURE_DIR = FIXTURES / "fixtures"
CLI = FIXTURES / "crdttext_check.py"


class PreviewTests(unittest.TestCase):
    def test_editor_preview(self):
        data = json.loads((FIXTURE_DIR / "basic_crdttext.json").read_text(encoding="utf-8"))
        report = evaluate_case(data)
        self.assertTrue(report["converged"])
        self.assertEqual(report["replicas"], [
            {"replica": name, "text": "你好!", "clock": 4, "pending": 0,
             "spans": [{"text": "你好", "marks": {"bold": True}}, {"text": "!", "marks": {}}]}
            for name in data["replicas"]
        ])

    def test_empty_replica(self):
        data = {"name": "blank", "replicas": ["solo"], "ops": [], "deliveries": {}}
        self.assertEqual(evaluate_case(data)["replicas"], [
            {"replica": "solo", "text": "", "clock": 0, "pending": 0, "spans": []},
        ])

    def test_redelivery_of_applied_insert(self):
        data = {"name": "again", "replicas": ["solo"],
                "ops": [{"id": "1@solo", "type": "insert", "after": None, "char": "字"}],
                "deliveries": {"solo": ["1@solo", "1@solo"]}}
        self.assertEqual(evaluate_case(data)["replicas"][0]["text"], "字")


def concurrent_case():
    return {
        "name": "concurrent", "replicas": ["a", "b"],
        "ops": [
            {"id": "1@a", "type": "insert", "after": None, "char": "A"},
            {"id": "2@a", "type": "insert", "after": "1@a", "char": "B"},
            {"id": "2@b", "type": "insert", "after": "1@a", "char": "X"},
            {"id": "3@b", "type": "mark", "mark": "bold", "value": True,
             "start": None, "end": None},
        ],
        "deliveries": {},
    }


class OrderIndependenceTests(unittest.TestCase):
    def test_every_delivery_permutation_converges(self):
        data = concurrent_case()
        ids = [op["id"] for op in data["ops"]]
        canonical = None
        for perm in itertools.permutations(ids):
            data["deliveries"] = {"a": list(perm), "b": list(reversed(perm))}
            report = evaluate_case(data)
            self.assertTrue(report["converged"], perm)
            for state in report["replicas"]:
                self.assertEqual((state["text"], state["spans"], state["pending"]),
                                 ("AXB", [{"text": "AXB", "marks": {"bold": True}}], 0))
                if canonical is None:
                    canonical = state["spans"]
                self.assertEqual(state["spans"], canonical)

    def test_shuffled_strict_fixture_matches_sequential(self):
        data = json.loads((FIXTURE_DIR / "strict_crdttext.json").read_text(encoding="utf-8"))
        report = evaluate_case(data)
        self.assertTrue(report["converged"])
        expected = [
            {"text": "AX", "marks": {"link": "/docs"}},
            {"text": "YC", "marks": {"bold": True, "italic": True, "link": "/docs"}},
        ]
        for state in report["replicas"]:
            self.assertEqual(state["text"], "AXYC")
            self.assertEqual(state["spans"], expected)
            self.assertEqual(state["pending"], 0)

    def test_duplicate_deliveries_are_idempotent(self):
        data = concurrent_case()
        ids = [op["id"] for op in data["ops"]]
        data["deliveries"] = {"a": ids + ids + list(reversed(ids)),
                              "b": list(reversed(ids)) * 3}
        report = evaluate_case(data)
        self.assertTrue(report["converged"])
        self.assertEqual([s["text"] for s in report["replicas"]], ["AXB", "AXB"])
        self.assertEqual([s["pending"] for s in report["replicas"]], [0, 0])


class PendingTests(unittest.TestCase):
    def test_missing_causal_reference_stays_pending(self):
        data = {
            "name": "wait", "replicas": ["a", "b"],
            "ops": [
                {"id": "1@a", "type": "insert", "after": None, "char": "A"},
                {"id": "2@b", "type": "insert", "after": "1@a", "char": "B"},
            ],
            "deliveries": {"b": ["2@b"], "a": ["1@a", "2@b"]},
        }
        report = evaluate_case(data)
        self.assertFalse(report["converged"])
        a_state, b_state = report["replicas"]
        self.assertEqual((a_state["text"], a_state["pending"], a_state["clock"]),
                         ("AB", 0, 2))
        self.assertEqual((b_state["text"], b_state["pending"], b_state["clock"]),
                         ("", 1, 2))

    def test_buffered_chain_drains_cascading(self):
        data = {
            "name": "cascade", "replicas": ["a", "b"],
            "ops": [
                {"id": "1@a", "type": "insert", "after": None, "char": "A"},
                {"id": "2@b", "type": "insert", "after": "1@a", "char": "B"},
                {"id": "3@a", "type": "insert", "after": "2@b", "char": "C"},
            ],
            "deliveries": {"a": ["3@a", "2@b", "1@a"], "b": []},
        }
        a_state = evaluate_case(data)["replicas"][0]
        self.assertEqual((a_state["text"], a_state["pending"]), ("ABC", 0))

    def test_mark_and_delete_wait_for_their_references(self):
        data = {
            "name": "held", "replicas": ["solo"],
            "ops": [
                {"id": "1@solo", "type": "insert", "after": None, "char": "A"},
                {"id": "2@solo", "type": "delete", "target": "1@solo"},
                {"id": "3@solo", "type": "mark", "mark": "bold", "value": True,
                 "start": {"id": "1@solo", "side": "before"},
                 "end": {"id": "1@solo", "side": "after"}},
            ],
            "deliveries": {"solo": ["3@solo", "2@solo"]},
        }
        state = evaluate_case(data)["replicas"][0]
        self.assertEqual(state["text"], "")
        self.assertEqual(state["spans"], [])
        self.assertEqual(state["pending"], 2)


class TombstoneTests(unittest.TestCase):
    def test_insert_after_deleted_node_and_redelivered_delete(self):
        data = {
            "name": "tomb", "replicas": ["a", "b"],
            "ops": [
                {"id": "1@a", "type": "insert", "after": None, "char": "A"},
                {"id": "2@a", "type": "insert", "after": "1@a", "char": "B"},
                {"id": "3@a", "type": "delete", "target": "2@a"},
                {"id": "4@a", "type": "insert", "after": "2@a", "char": "C"},
            ],
            "deliveries": {
                "a": ["1@a", "2@a", "3@a", "3@a", "4@a"],
                "b": ["4@a", "3@a", "2@a", "1@a"],
            },
        }
        report = evaluate_case(data)
        self.assertTrue(report["converged"])
        for state in report["replicas"]:
            self.assertEqual(state["text"], "AC")
            self.assertEqual(state["spans"], [{"text": "AC", "marks": {}}])


class PeritextBoundaryTests(unittest.TestCase):
    def test_tight_range_styles_only_its_character(self):
        data = {
            "name": "tight", "replicas": ["solo"],
            "ops": [
                {"id": "1@solo", "type": "insert", "after": None, "char": "A"},
                {"id": "2@solo", "type": "insert", "after": "1@solo", "char": "B"},
                {"id": "3@solo", "type": "mark", "mark": "bold", "value": True,
                 "start": {"id": "1@solo", "side": "before"},
                 "end": {"id": "1@solo", "side": "after"}},
            ],
            "deliveries": {"solo": ["1@solo", "2@solo", "3@solo"]},
        }
        self.assertEqual(evaluate_case(data)["replicas"][0]["spans"], [
            {"text": "A", "marks": {"bold": True}},
            {"text": "B", "marks": {}},
        ])

    def test_concurrent_insert_inside_open_range_inherits_mark(self):
        data = {
            "name": "grow", "replicas": ["a", "b"],
            "ops": [
                {"id": "1@a", "type": "insert", "after": None, "char": "A"},
                {"id": "2@a", "type": "insert", "after": "1@a", "char": "B"},
                {"id": "3@a", "type": "mark", "mark": "bold", "value": True,
                 "start": {"id": "1@a", "side": "after"},
                 "end": {"id": "2@a", "side": "before"}},
                {"id": "2@b", "type": "insert", "after": "1@a", "char": "X"},
            ],
            "deliveries": {"a": ["1@a", "2@a", "3@a", "2@b"],
                           "b": ["2@b", "3@a", "2@a", "1@a"]},
        }
        report = evaluate_case(data)
        self.assertTrue(report["converged"])
        self.assertEqual(report["replicas"][0]["spans"], [
            {"text": "A", "marks": {}},
            {"text": "X", "marks": {"bold": True}},
            {"text": "B", "marks": {}},
        ])

    def test_null_mark_removes_style_by_rank(self):
        data = json.loads((FIXTURE_DIR / "strict_crdttext.json").read_text(encoding="utf-8"))
        state = evaluate_case(data)["replicas"][0]
        # 6@b (bold=null) outranks 5@a on X because (6, b) > (5, a).
        x_span = next(span for span in state["spans"] if "X" in span["text"])
        self.assertNotIn("bold", x_span["marks"])


class ValidationTests(unittest.TestCase):
    def assert_code(self, code, payload):
        with self.assertRaises(CaseError) as ctx:
            evaluate_case(payload)
        self.assertEqual(ctx.exception.code, code)

    def base(self):
        return {
            "name": "ok", "replicas": ["a", "b"],
            "ops": [
                {"id": "1@a", "type": "insert", "after": None, "char": "A"},
                {"id": "2@b", "type": "insert", "after": "1@a", "char": "B"},
            ],
            "deliveries": {"a": ["1@a", "2@b"], "b": ["1@a"]},
        }

    def test_bad_schema_cases(self):
        self.assert_code("BAD_SCHEMA", {})
        bad_name = self.base()
        bad_name["name"] = ""
        self.assert_code("BAD_SCHEMA", bad_name)
        bad_replica = self.base()
        bad_replica["replicas"] = ["a", "A"]
        self.assert_code("BAD_SCHEMA", bad_replica)
        dup_replica = self.base()
        dup_replica["replicas"] = ["a", "a"]
        self.assert_code("BAD_SCHEMA", dup_replica)
        bad_char = self.base()
        bad_char["ops"][0]["char"] = "AB"
        self.assert_code("BAD_SCHEMA", bad_char)
        bad_side = self.base()
        bad_side["ops"].append({"id": "3@a", "type": "mark", "mark": "bold",
                                "value": True, "start": None,
                                "end": {"id": "1@a", "side": "left"}})
        self.assert_code("BAD_SCHEMA", bad_side)
        bad_link = self.base()
        bad_link["ops"].append({"id": "3@a", "type": "mark", "mark": "link",
                                "value": "", "start": None, "end": None})
        self.assert_code("BAD_SCHEMA", bad_link)
        bad_bool = self.base()
        bad_bool["ops"].append({"id": "3@a", "type": "mark", "mark": "italic",
                                "value": "yes", "start": None, "end": None})
        self.assert_code("BAD_SCHEMA", bad_bool)

    def test_bad_id_cases(self):
        for bad_id in ("1", "1@", "@a", "x@a", "0@a", "-3@a"):
            data = self.base()
            data["ops"][0]["id"] = bad_id
            self.assert_code("BAD_ID", data)

    def test_unknown_replica_cases(self):
        data = self.base()
        data["ops"][0]["id"] = "1@c"
        self.assert_code("UNKNOWN_REPLICA", data)
        data = self.base()
        data["deliveries"]["c"] = []
        self.assert_code("UNKNOWN_REPLICA", data)

    def test_duplicate_id(self):
        data = self.base()
        data["ops"].append(dict(data["ops"][0]))
        self.assert_code("DUPLICATE_ID", data)

    def test_unknown_op_in_delivery(self):
        data = self.base()
        data["deliveries"]["a"] = ["9@a"]
        self.assert_code("UNKNOWN_OP", data)

    def test_bad_ref_cases(self):
        data = self.base()
        data["ops"][1]["after"] = "9@a"
        self.assert_code("BAD_REF", data)
        data = self.base()
        data["ops"].append({"id": "3@a", "type": "delete", "target": "9@a"})
        self.assert_code("BAD_REF", data)
        data = self.base()
        data["ops"].append({"id": "3@a", "type": "mark", "mark": "bold",
                            "value": True, "start": {"id": "9@a", "side": "before"},
                            "end": None})
        self.assert_code("BAD_REF", data)
        # A delete may only target an insert.
        data = self.base()
        data["ops"].append({"id": "3@a", "type": "mark", "mark": "bold",
                            "value": True, "start": None, "end": None})
        data["ops"].append({"id": "4@a", "type": "delete", "target": "3@a"})
        self.assert_code("BAD_REF", data)

    def test_clock_order_cases(self):
        data = self.base()
        # 1@a cannot point at a later operation of its own replica.
        data["ops"].append({"id": "2@a", "type": "insert",
                            "after": "1@a", "char": "C"})
        data["ops"][0]["after"] = "2@a"
        self.assert_code("CLOCK_ORDER", data)
        data = self.base()
        data["ops"][0]["after"] = "1@a"
        self.assert_code("CLOCK_ORDER", data)


class CliBatchTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(CLI), *args],
            cwd=FIXTURES, capture_output=True, text=True,
        )

    def test_batch_flags_invalid_file_but_keeps_valid_one(self):
        valid = FIXTURE_DIR / "basic_crdttext.json"
        invalid = FIXTURE_DIR / "strict_crdttext.json"
        tmp = FIXTURES / "tmp_bad_case.json"
        try:
            tmp.write_text(json.dumps({"name": "x", "replicas": ["a"],
                                       "ops": [{"id": "bad", "type": "insert",
                                                "after": None, "char": "A"}],
                                       "deliveries": {}}), encoding="utf-8")
            proc = self.run_cli(str(valid), str(tmp), str(invalid))
            self.assertEqual(proc.returncode, 1)
            reports = json.loads(proc.stdout)
            self.assertEqual([item["valid"] for item in reports], [True, False, True])
            self.assertEqual(reports[1]["error"], "BAD_ID")
            self.assertEqual(reports[1]["name"], "x")
            self.assertIsNone(reports[1]["replicas"])
        finally:
            tmp.unlink(missing_ok=True)

    def test_malformed_json_reports_bad_schema(self):
        tmp = FIXTURES / "tmp_malformed.json"
        try:
            tmp.write_text("{not json", encoding="utf-8")
            proc = self.run_cli(str(tmp))
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)[0]
            self.assertFalse(report["valid"])
            self.assertEqual(report["error"], "BAD_SCHEMA")
            # Missing name falls back to the file stem.
            self.assertEqual(report["name"], "tmp_malformed")
        finally:
            tmp.unlink(missing_ok=True)

    def test_missing_name_falls_back_to_file_stem(self):
        tmp = FIXTURES / "tmp_noname.json"
        try:
            tmp.write_text(json.dumps({"replicas": ["a"], "ops": [],
                                       "deliveries": {}}), encoding="utf-8")
            proc = self.run_cli(str(tmp))
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)[0]
            self.assertEqual((report["valid"], report["error"], report["name"]),
                             (False, "BAD_SCHEMA", "tmp_noname"))
        finally:
            tmp.unlink(missing_ok=True)

    def test_no_arguments_exits_two(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 2)
