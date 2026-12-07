import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fluentl10n import BadFixture, replay  # noqa: E402


class CliTests(unittest.TestCase):
    def run_cli(self, fixture_path):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "fluentl10n_check.py"), str(fixture_path)],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )

    def test_basic_fixture(self):
        result = subprocess.check_output(
            [sys.executable, "-B", "fluentl10n_check.py", "fixtures/basic_fluentl10n.json"],
            text=True,
            cwd=str(ROOT),
        )
        report = json.loads(result)
        self.assertEqual(report["results"][0]["value"], "Hello, Ada!")

    def test_content_preview_fixture(self):
        result = self.run_cli(ROOT / "fixtures" / "content_preview.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(
            report["diagnostics"],
            [{"code": "SYNTAX", "target": "bad", "line": 13}],
        )
        by_id = {item["id"]: item for item in report["results"]}
        self.assertIn("Northwind", by_id["panel.title"]["value"])
        self.assertIn("Northwind's", by_id["panel.title"]["value"])
        self.assertEqual(by_id["summary"]["errors"], [])
        self.assertIn("5", by_id["summary"]["value"])
        self.assertEqual(by_id["footer"]["errors"], [])

    def test_requires_fixture(self):
        result = subprocess.run(
            [sys.executable, "-B", "fluentl10n_check.py"],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)

    def test_missing_fixture_is_bad_fixture(self):
        result = self.run_cli(ROOT / "does-not-exist.json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {"error": {"code": "BAD_FIXTURE"}})

    def test_invalid_fixture_document(self):
        with self.assertRaises(BadFixture):
            replay(["not", "an", "object"])
        with self.assertRaises(BadFixture):
            replay({"resource": "ok = 1"})


class ParserFeatureTests(unittest.TestCase):
    def replay_resource(self, resource, queries, locale="en", use_isolating=False):
        return replay(
            {
                "resource": resource,
                "queries": queries,
                "locale": locale,
                "use_isolating": use_isolating,
            }
        )

    def test_multiline_text_and_literals(self):
        resource = """intro =
    Hello
    world

literal = { "A" }-{ 42 }
escaped = \\{not a placeable\\} { "x" }
"""
        report = self.replay_resource(
            resource,
            [
                {"id": "intro"},
                {"id": "literal"},
                {"id": "escaped"},
            ],
        )
        values = {item["id"]: item["value"] for item in report["results"]}
        self.assertEqual(values["intro"], "Hello\nworld")
        self.assertEqual(values["literal"], "A-42")
        self.assertEqual(values["escaped"], "{not a placeable} x")
        self.assertEqual(report["diagnostics"], [])

    def test_comments_preserve_line_numbers(self):
        resource = "# resource comment\n## group\n### message group\ngood = OK\nbad = { ! }\n"
        report = self.replay_resource(resource, [{"id": "good"}])
        self.assertEqual(
            report["diagnostics"],
            [{"code": "SYNTAX", "target": "bad", "line": 5}],
        )
        self.assertEqual(report["results"][0]["value"], "OK")

    def test_attributes_terms_and_named_arguments(self):
        resource = """-brand = { $case ->
    [genitive] Northwind's
   *[other] Northwind
}
panel =
    .title = Notes from { -brand(case: "genitive") }
"""
        report = self.replay_resource(resource, [{"id": "panel.title"}])
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual(report["results"][0]["value"], "Notes from Northwind's")
        self.assertEqual(report["results"][0]["errors"], [])

    def test_language_plural_and_nested_select(self):
        resource = """plural = { $n ->
    [0] Zero exact
    [one] один
    [few] несколько
    [many] много
   *[other] прочее
}
nested = { $kind ->
    [a] { $n ->
        [one] A-one
       *[other] A-other
    }
   *[b] B-default
}
case_select = { $case ->
    [genitive] Genitive
   *[other] Other
}
"""
        report = self.replay_resource(
            resource,
            [
                {"id": "plural", "vars": {"n": 0}},
                {"id": "plural", "vars": {"n": 1}},
                {"id": "plural", "vars": {"n": 2}},
                {"id": "plural", "vars": {"n": 5}},
                {"id": "nested", "vars": {"kind": "a", "n": 1}},
                {"id": "nested", "vars": {"kind": "a", "n": 5}},
                {"id": "case_select", "vars": {"case": "genitive"}},
            ],
            locale="ru-RU",
        )
        values = [item["value"] for item in report["results"]]
        self.assertEqual(values[:4], ["Zero exact", "один", "несколько", "много"])
        self.assertEqual(values[4:7], ["A-one", "A-other", "Genitive"])

    def test_inline_select_variants(self):
        resource = 'inline = { $n -> [one] One *[other] Other }\n'
        report = self.replay_resource(
            resource,
            [
                {"id": "inline", "vars": {"n": 1}},
                {"id": "inline", "vars": {"n": 5}},
            ],
        )
        self.assertEqual([item["value"] for item in report["results"]], ["One", "Other"])
        self.assertEqual(report["diagnostics"], [])

    def test_isolating_configuration(self):
        resource = "greeting = Hello, { $name }!"
        plain = self.replay_resource(
            resource, [{"id": "greeting", "vars": {"name": "שלום"}}], use_isolating=False
        )
        isolated = self.replay_resource(
            resource, [{"id": "greeting", "vars": {"name": "שלום"}}], use_isolating=True
        )
        self.assertEqual(plain["results"][0]["value"], "Hello, שלום!")
        self.assertEqual(
            isolated["results"][0]["value"],
            "Hello, \u2068שלום\u2069!",
        )

        missing = self.replay_resource(
            "greeting = Hello, { $name }!",
            [{"id": "greeting"}],
            use_isolating=True,
        )
        self.assertEqual(missing["results"][0]["value"], "Hello, {$name}!")
        self.assertEqual(
            missing["results"][0]["errors"],
            [{"code": "MISSING_VARIABLE", "target": "$name"}],
        )

    def test_bad_duplicate_missing_cycle_and_unknown_function_are_isolated(self):
        resource = """good = Good { $name }
dup = first
dup = second
broken = { ! }
cycle_a = { cycle_b }
cycle_b = { cycle_a }
missing_ref = { absent }
parent =
    .title = Attr
unknown = { NUMBER($count) }
"""
        report = self.replay_resource(
            resource,
            [
                {"id": "good", "vars": {"name": "Ada"}},
                {"id": "dup"},
                {"id": "broken"},
                {"id": "cycle_a"},
                {"id": "missing_ref"},
                {"id": "parent"},
                {"id": "parent.title"},
                {"id": "unknown"},
                {"id": "missing_variable"},
            ],
        )
        diagnostics = report["diagnostics"]
        self.assertIn({"code": "SYNTAX", "target": "broken", "line": 4}, diagnostics)
        self.assertIn({"code": "DUPLICATE_ID", "target": "dup", "line": 3}, diagnostics)

        by_id = {}
        for item in report["results"]:
            by_id.setdefault(item["id"], []).append(item)

        self.assertEqual(by_id["good"][0]["value"], "Good Ada")
        self.assertEqual(by_id["dup"][0]["value"], "first")

        broken = by_id["broken"][0]
        self.assertEqual(broken["value"], "{broken}")
        self.assertEqual(
            broken["errors"],
            [{"code": "MISSING_REFERENCE", "target": "broken"}],
        )

        cycle = by_id["cycle_a"][0]
        self.assertTrue(any(error["code"] == "CYCLE" for error in cycle["errors"]))
        self.assertIn("{cycle_a}", cycle["value"])

        missing = by_id["missing_ref"][0]
        self.assertEqual(missing["value"], "{absent}")
        self.assertEqual(
            missing["errors"],
            [{"code": "MISSING_REFERENCE", "target": "absent"}],
        )

        no_value = by_id["parent"][0]
        self.assertEqual(no_value["value"], "")
        self.assertEqual(no_value["errors"], [{"code": "NO_VALUE", "target": "parent"}])
        self.assertEqual(by_id["parent.title"][0]["value"], "Attr")

        unknown = by_id["unknown"][0]
        self.assertEqual(
            unknown["errors"], [{"code": "UNKNOWN_FUNCTION", "target": "NUMBER"}]
        )
        self.assertEqual(unknown["value"], "{NUMBER}")

        missing_query = by_id["missing_variable"][0]
        self.assertEqual(missing_query["value"], "{missing_variable}")
        self.assertEqual(
            missing_query["errors"],
            [{"code": "MISSING_REFERENCE", "target": "missing_variable"}],
        )
