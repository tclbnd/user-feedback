import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unitgraph import (  # noqa: E402
    UnitGraphError,
    analyze_units,
    evaluate_case,
    expand_specifiers,
    merge_unit_with_dropins,
    parse_unit_text,
)
import unitgraph_check  # noqa: E402

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class BasicUnitGraphTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(load_fixture("basic_systemd.json"))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertEqual(r["boot_order"], ["db.service", "web.service"])
        self.assertFalse(r["has_cycle"])
        self.assertEqual(r["activated"], ["db.service", "web.service"])
        self.assertEqual(r["missing_dependencies"], [])
        self.assertEqual(r["conflicts"], [])
        self.assertEqual(r["cycle_nodes"], [])


class ParseUnitTextTest(unittest.TestCase):
    def test_sections_keys_and_values(self):
        text = "[Unit]\nDescription=A thing\nRequires=db.service\n[Service]\nExecStart=/bin/x\n"
        self.assertEqual(
            parse_unit_text(text),
            [
                ("Unit", "Description", "A thing"),
                ("Unit", "Requires", "db.service"),
                ("Service", "ExecStart", "/bin/x"),
            ],
        )

    def test_full_line_comments_and_blank_lines_are_skipped(self):
        text = "# leading hash comment\n\n; semicolon comment\n[Unit]\n# inside section\nDescription=ok\n"
        self.assertEqual(parse_unit_text(text), [("Unit", "Description", "ok")])

    def test_inline_hash_is_part_of_value(self):
        # The strict fixture relies on "#keep" surviving inside a value.
        directives = parse_unit_text("[Unit]\nDescription=App %p (%i) #keep\n")
        self.assertEqual(directives[0][2], "App %p (%i) #keep")

    def test_semicolon_in_value_is_not_a_comment_marker(self):
        directives = parse_unit_text("[Unit]\nDescription=a;b\n")
        self.assertEqual(directives[0][2], "a;b")

    def test_backslash_continuation_joins_fragments(self):
        text = "[Service]\nExecStart=/bin/echo hello \\\n  world\n"
        directives = parse_unit_text(text)
        self.assertEqual(len(directives), 1)
        section, key, value = directives[0]
        self.assertEqual((section, key), ("Service", "ExecStart"))
        self.assertIn("/bin/echo hello", value)
        self.assertIn("world", value)
        self.assertNotIn("\\", value)

    def test_continuation_crosses_hash_comment_line(self):
        text = (
            "[Service]\n"
            "ExecStart=/usr/bin/final \\\n"
            "# comment skipped\n"
            "--id=%i --unit=%n --pct=%%\n"
        )
        directives = parse_unit_text(text)
        self.assertEqual(
            directives,
            [("Service", "ExecStart", "/usr/bin/final --id=%i --unit=%n --pct=%%")],
        )

    def test_continuation_crosses_semicolon_comment_and_blank(self):
        text = "ExecStart=/bin/a \\\n; note\n\n/bin/b\n"
        # No section header: parser must still surface a clear error only if
        # the directive ends up before a section; here wrap with a section.
        text = "[Service]\n" + text
        directives = parse_unit_text(text)
        self.assertEqual(directives[0][2], "/bin/a /bin/b")

    def test_multi_fragment_continuation_chain(self):
        text = "[Service]\nExecStart=/bin/cmd \\\n--flag1 \\\n--flag2\n"
        value = parse_unit_text(text)[0][2]
        self.assertEqual(value, "/bin/cmd --flag1 --flag2")

    def test_continuation_at_eof_does_not_leak_backslash(self):
        directives = parse_unit_text("[Service]\nExecStart=/bin/cmd \\\n")
        self.assertEqual(directives[0][2], "/bin/cmd")

    def test_invalid_line_without_equals_raises(self):
        with self.assertRaises(UnitGraphError):
            parse_unit_text("[Unit]\nthis is not a directive\n")

    def test_directive_before_section_raises(self):
        with self.assertRaises(UnitGraphError):
            parse_unit_text("Key=value\n[Unit]\n")

    def test_empty_key_raises(self):
        with self.assertRaises(UnitGraphError):
            parse_unit_text("[Unit]\n=value\n")

    def test_non_string_text_raises(self):
        with self.assertRaises(UnitGraphError):
            parse_unit_text(None)


class SpecifierExpansionTest(unittest.TestCase):
    def test_template_instance_specifiers(self):
        name = "app@blue.service"
        self.assertEqual(expand_specifiers("%n", name), "app@blue.service")
        self.assertEqual(expand_specifiers("%N", name), "app@blue")
        self.assertEqual(expand_specifiers("%p", name), "app")
        self.assertEqual(expand_specifiers("%i", name), "blue")

    def test_percent_percent_becomes_literal_percent(self):
        self.assertEqual(expand_specifiers("--pct=%%", "app@blue.service"), "--pct=%")
        self.assertEqual(expand_specifiers("100%%", "db.service"), "100%")

    def test_single_pass_does_not_rescan_replacement(self):
        # %% yields a literal '%' and must not then be interpreted as %n.
        self.assertEqual(expand_specifiers("%%n", "app@blue.service"), "%n")
        # Replacement values (names contain no specifiers here, but the scan
        # must be single-pass by construction): mixed fixture-style string.
        self.assertEqual(
            expand_specifiers("%i/%n/%%", "app@blue.service"),
            "blue/app@blue.service/%",
        )

    def test_plain_unit_prefix_equals_suffixless_name(self):
        self.assertEqual(expand_specifiers("%p", "db.service"), "db")
        self.assertEqual(expand_specifiers("%N", "db.service"), "db")
        self.assertEqual(expand_specifiers("%i", "db.service"), "")

    def test_template_unit_itself_has_empty_instance(self):
        self.assertEqual(expand_specifiers("%p-%i", "app@.service"), "app-")

    def test_unknown_specifier_is_preserved(self):
        self.assertEqual(expand_specifiers("%x-%p", "app@blue.service"), "%x-app")
        self.assertEqual(expand_specifiers("trailing%", "app@blue.service"), "trailing%")


class MergeDropinTest(unittest.TestCase):
    def test_main_file_only_is_normalized_sorted(self):
        merged = merge_unit_with_dropins(
            "svc.service",
            "[Service]\nExecStart=/bin/svc\n[Unit]\nAfter=b.service\nAfter=a.service\n",
        )
        self.assertEqual(list(merged.keys()), ["Service", "Unit"])
        self.assertEqual(list(merged["Unit"].keys()), ["After"])
        # Repeated scalar-ish assignment? After is a list key: two lines append
        # in order with de-dup.
        self.assertEqual(merged["Unit"]["After"], ["b.service", "a.service"])
        self.assertEqual(merged["Service"]["ExecStart"], ["/bin/svc"])

    def test_dropins_applied_in_ascii_filename_order(self):
        # Dict insertion order is deliberately reverse of ASCII order.
        dropins = {
            "20-late.conf": "[Unit]\nAfter=two.service\n",
            "10-reset.conf": "[Unit]\nAfter=\nAfter=one.service\n",
        }
        merged = merge_unit_with_dropins(
            "svc.service", "[Unit]\nAfter=main.service\n", dropins
        )
        self.assertEqual(merged["Unit"]["After"], ["one.service", "two.service"])

    def test_empty_assignment_resets_space_list(self):
        merged = merge_unit_with_dropins(
            "app@blue.service",
            "[Unit]\nRequires=db.service cache.service\nAfter=db.service\n",
            {"10-reset.conf": "[Unit]\nAfter=\nAfter=cache.service\n"},
        )
        self.assertEqual(merged["Unit"]["After"], ["cache.service"])
        # Requires untouched by the drop-in keeps both words.
        self.assertEqual(merged["Unit"]["Requires"], ["db.service", "cache.service"])

    def test_empty_assignment_resets_line_list_before_reappend(self):
        merged = merge_unit_with_dropins(
            "app@blue.service",
            "[Service]\nExecStart=/usr/bin/old\nEnvironment=A=1\n",
            {
                "10-reset.conf": "[Service]\nExecStart=\nExecStart=/usr/bin/mid\nEnvironment=\n",
                "20-override.conf": "[Service]\nExecStart=/usr/bin/final \\\n# c\n--x=%i\n",
            },
        )
        self.assertEqual(
            merged["Service"]["ExecStart"],
            ["/usr/bin/mid", "/usr/bin/final --x=blue"],
        )
        self.assertEqual(merged["Service"]["Environment"], [])

    def test_empty_scalar_assignment_deletes_key(self):
        merged = merge_unit_with_dropins(
            "svc.service",
            "[Unit]\nDescription=hello\n",
            {"10-clear.conf": "[Unit]\nDescription=\n"},
        )
        self.assertNotIn("Description", merged["Unit"])

    def test_scalar_last_assignment_wins(self):
        merged = merge_unit_with_dropins(
            "svc.service",
            "[Unit]\nDescription=first\n",
            {"10-d.conf": "[Unit]\nDescription=second\n",
             "20-d.conf": "[Unit]\nDescription=third\n"},
        )
        self.assertEqual(merged["Unit"]["Description"], "third")

    def test_space_list_order_preserving_dedup(self):
        merged = merge_unit_with_dropins(
            "svc.service",
            "[Unit]\nWants=a.target b.target a.target c.target b.target\n",
        )
        self.assertEqual(
            merged["Unit"]["Wants"], ["a.target", "b.target", "c.target"]
        )

    def test_install_list_keys_merge(self):
        merged = merge_unit_with_dropins(
            "svc.service",
            "[Install]\nWantedBy=multi-user.target\n",
            {"10-i.conf": "[Install]\nWantedBy=multi-user.target graphical.target\nRequiredBy=foo.target\n"},
        )
        self.assertEqual(
            merged["Install"]["WantedBy"], ["multi-user.target", "graphical.target"]
        )
        self.assertEqual(merged["Install"]["RequiredBy"], ["foo.target"])

    def test_environment_lines_append_verbatim(self):
        merged = merge_unit_with_dropins(
            "svc.service",
            "[Service]\nEnvironment=A=1\nEnvironment=B=two words\n",
        )
        self.assertEqual(merged["Service"]["Environment"], ["A=1", "B=two words"])

    def test_placeholders_expanded_through_merge(self):
        merged = merge_unit_with_dropins(
            "app@blue.service",
            "[Unit]\nDescription=App %p (%i)\n",
            {"d.conf": "[Service]\nExecStart=/bin/run --name=%n --base=%N --pct=%%\n"},
        )
        self.assertEqual(merged["Unit"]["Description"], "App app (blue)")
        self.assertEqual(
            merged["Service"]["ExecStart"],
            ["/bin/run --name=app@blue.service --base=app@blue --pct=%"],
        )

    def test_output_sections_and_keys_are_sorted(self):
        merged = merge_unit_with_dropins(
            "svc.service", "[Zeta]\nz=1\n[Alpha]\ny=2\na=3\n"
        )
        self.assertEqual(list(merged.keys()), ["Alpha", "Zeta"])
        self.assertEqual(list(merged["Alpha"].keys()), ["a", "y"])

    def test_invalid_unit_suffix_raises(self):
        with self.assertRaises(UnitGraphError):
            merge_unit_with_dropins("app.txt", "[Unit]\n")

    def test_path_like_unit_name_raises(self):
        with self.assertRaises(UnitGraphError):
            merge_unit_with_dropins("../evil.service", "[Unit]\n")

    def test_invalid_dropin_names_raise(self):
        with self.assertRaises(UnitGraphError):
            merge_unit_with_dropins("svc.service", "[Unit]\n", {"../x.conf": "[Unit]\n"})
        with self.assertRaises(UnitGraphError):
            merge_unit_with_dropins("svc.service", "[Unit]\n", {"override.txt": "[Unit]\n"})

    def test_dropins_must_be_mapping(self):
        with self.assertRaises(UnitGraphError):
            merge_unit_with_dropins("svc.service", "[Unit]\n", ["not", "a", "dict"])


class AnalyzeClosureAndDepsTest(unittest.TestCase):
    def analyze(self, units, target=None):
        return analyze_units(units, target)

    def test_default_activation_is_every_defined_unit_sorted(self):
        r = self.analyze([
            {"name": "b.service", "content": "[Unit]\n"},
            {"name": "a.service", "content": "[Unit]\n"},
        ])
        self.assertEqual(r["activated"], ["a.service", "b.service"])
        self.assertEqual(list(r["units"].keys()), ["a.service", "b.service"])

    def test_closure_follows_requires_binds_to_wants(self):
        units = [
            {"name": "target.service", "content": "[Unit]\nRequires=db.service\nBindsTo=sock.socket\nWants=cache.service\n"},
            {"name": "db.service", "content": "[Unit]\nWants=db-helper.service\n"},
            {"name": "sock.socket", "content": "[Unit]\n"},
            {"name": "cache.service", "content": "[Unit]\n"},
            {"name": "db-helper.service", "content": "[Unit]\n"},
            {"name": "lonely.service", "content": "[Unit]\n"},
        ]
        r = self.analyze(units, ["target.service"])
        self.assertEqual(
            r["activated"],
            ["cache.service", "db-helper.service", "db.service", "sock.socket", "target.service"],
        )
        self.assertNotIn("lonely.service", r["activated"])

    def test_target_must_be_defined(self):
        with self.assertRaises(UnitGraphError):
            self.analyze([{"name": "a.service", "content": "[Unit]\n"}], ["ghost.service"])

    def test_empty_target_list_rejected(self):
        with self.assertRaises(UnitGraphError):
            self.analyze([{"name": "a.service", "content": "[Unit]\n"}], [])

    def test_empty_units_rejected(self):
        with self.assertRaises(UnitGraphError):
            analyze_units([])

    def test_duplicate_unit_names_rejected(self):
        with self.assertRaises(UnitGraphError):
            self.analyze([
                {"name": "a.service", "content": "[Unit]\n"},
                {"name": "a.service", "content": "[Unit]\n"},
            ])

    def test_missing_dependencies_hard_and_soft_sorted_dedup(self):
        units = [
            {"name": "a.service", "content": (
                "[Unit]\n"
                "Requires=hard-one.service hard-two.service\n"
                "BindsTo=bound.socket\n"
                "Wants=soft-one.service soft-one.service\n"
            )},
        ]
        r = self.analyze(units)
        self.assertEqual(
            r["missing_dependencies"],
            [
                {"unit": "a.service", "relation": "BindsTo", "target": "bound.socket", "hard": True},
                {"unit": "a.service", "relation": "Requires", "target": "hard-one.service", "hard": True},
                {"unit": "a.service", "relation": "Requires", "target": "hard-two.service", "hard": True},
                {"unit": "a.service", "relation": "Wants", "target": "soft-one.service", "hard": False},
            ],
        )

    def test_missing_dep_of_non_activated_unit_not_reported_under_target(self):
        units = [
            {"name": "target.service", "content": "[Unit]\n"},
            {"name": "idle.service", "content": "[Unit]\nRequires=ghost.service\n"},
        ]
        r = self.analyze(units, ["target.service"])
        self.assertEqual(r["missing_dependencies"], [])
        # But the merged record of the idle unit is still present in units.
        self.assertIn("idle.service", r["units"])

    def test_conflicts_do_not_activate_units(self):
        units = [
            {"name": "a.service", "content": "[Unit]\nConflicts=b.service c.service\n"},
            {"name": "b.service", "content": "[Unit]\n"},
            {"name": "c.service", "content": "[Unit]\n"},
        ]
        # Conflicts is not an activation relation: with an explicit target the
        # conflicting parties are not pulled into the activation set.
        r = self.analyze(units, ["a.service"])
        self.assertEqual(r["activated"], ["a.service"])
        self.assertEqual(r["conflicts"], [])

    def test_conflict_pairs_sorted_internal_and_list_dedup(self):
        units = [
            {"name": "a.service", "content": "[Unit]\nConflicts=b.service c.service\n"},
            {"name": "b.service", "content": "[Unit]\nConflicts=a.service\n"},
            {"name": "c.service", "content": "[Unit]\nConflicts=a.service\n"},
        ]
        r = self.analyze(units)  # default: every defined unit activated
        self.assertEqual(
            r["conflicts"],
            [["a.service", "b.service"], ["a.service", "c.service"]],
        )

    def test_conflict_reported_when_both_parties_activated_via_wants(self):
        units = [
            {"name": "app.service", "content": "[Unit]\nRequires=db.service\n"},
            {"name": "db.service", "content": "[Unit]\nConflicts=legacy.service\n"},
            {"name": "cache.service", "content": "[Unit]\nWants=legacy.service\n"},
            {"name": "legacy.service", "content": "[Unit]\n"},
        ]
        r = self.analyze(units, ["app.service", "cache.service"])
        self.assertIn("legacy.service", r["activated"])
        self.assertEqual(r["conflicts"], [["db.service", "legacy.service"]])


class TopologyTest(unittest.TestCase):
    def order(self, units, target=None):
        return analyze_units(units, target)

    def test_lexicographically_smallest_topological_order(self):
        units = [
            {"name": "a.service", "content": "[Unit]\nAfter=c.service b.service\n"},
            {"name": "b.service", "content": "[Unit]\n"},
            {"name": "c.service", "content": "[Unit]\n"},
        ]
        r = self.order(units)
        self.assertEqual(r["boot_order"], ["b.service", "c.service", "a.service"])
        self.assertFalse(r["has_cycle"])
        self.assertEqual(r["cycle_nodes"], [])

    def test_after_and_before_edges_compose(self):
        units = [
            {"name": "app.service", "content": "[Unit]\nAfter=cache.service\n"},
            {"name": "db.service", "content": "[Unit]\nBefore=cache.service\n"},
            {"name": "cache.service", "content": "[Unit]\n"},
        ]
        r = self.order(units)
        self.assertEqual(r["boot_order"], ["db.service", "cache.service", "app.service"])

    def test_ordering_reference_outside_activation_is_ignored(self):
        units = [
            {"name": "app.service", "content": "[Unit]\nAfter=missing-order.service\n"},
            {"name": "other.service", "content": "[Unit]\n"},
        ]
        r = self.order(units, ["app.service"])
        self.assertEqual(r["boot_order"], ["app.service"])
        self.assertFalse(r["has_cycle"])

    def test_cycle_empties_order_and_reports_only_cyclic_scc(self):
        units = [
            {"name": "alpha.service", "content": "[Unit]\nAfter=beta.service\n"},
            {"name": "beta.service", "content": "[Unit]\nAfter=alpha.service\n"},
            {"name": "gamma.service", "content": "[Unit]\nAfter=alpha.service\n"},
        ]
        r = self.order(units)
        self.assertTrue(r["has_cycle"])
        self.assertEqual(r["boot_order"], [])
        # gamma is downstream of the cycle but not in it.
        self.assertEqual(r["cycle_nodes"], ["alpha.service", "beta.service"])

    def test_self_loop_is_cycle(self):
        r = self.order([{"name": "s.service", "content": "[Unit]\nAfter=s.service\n"}])
        self.assertTrue(r["has_cycle"])
        self.assertEqual(r["cycle_nodes"], ["s.service"])
        self.assertEqual(r["boot_order"], [])

    def test_conflict_does_not_remove_nodes_from_topology(self):
        units = [
            {"name": "a.service", "content": "[Unit]\nConflicts=b.service\nAfter=b.service\n"},
            {"name": "b.service", "content": "[Unit]\n"},
        ]
        r = self.order(units)
        self.assertEqual(r["conflicts"], [["a.service", "b.service"]])
        self.assertEqual(r["boot_order"], ["b.service", "a.service"])


class StrictFixtureGoldenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(load_fixture("strict_systemd.json"))
        cls.result = cls.report["results"][0]
        cls.app = cls.result["units"]["app@blue.service"]

    def test_case_valid(self):
        self.assertTrue(self.report["valid"])
        self.assertIsNone(self.report["error"])
        self.assertEqual(self.report["name"], "strict_systemd")
        self.assertEqual(self.result["op"], "analyze")

    def test_continuation_crossed_comment_and_expanded_single_pass(self):
        self.assertEqual(
            self.app["Service"]["ExecStart"],
            [
                "/usr/bin/mid",
                "/usr/bin/final --id=blue --unit=app@blue.service --pct=%",
            ],
        )
        # The continuation fragment must not have become a bogus directive.
        self.assertNotIn("--id", self.app["Service"])

    def test_empty_assignment_reset_removed_stale_values(self):
        self.assertEqual(self.app["Unit"]["After"], ["cache.service"])
        self.assertNotIn("/usr/bin/old", self.app["Service"]["ExecStart"])
        self.assertEqual(self.app["Service"]["Environment"], ["A=1"])

    def test_template_placeholders_expanded(self):
        self.assertEqual(self.app["Unit"]["Description"], "App app (blue) #keep")

    def test_activation_closure_scoped_to_target(self):
        self.assertEqual(
            self.result["activated"],
            ["app@blue.service", "cache.service", "db.service", "legacy.service"],
        )
        self.assertNotIn("unused.service", self.result["activated"])
        # All defined units are still present in the merged units map.
        self.assertEqual(
            list(self.result["units"].keys()),
            [
                "app@blue.service",
                "cache.service",
                "db.service",
                "legacy.service",
                "unused.service",
            ],
        )

    def test_conflict_and_topology(self):
        self.assertEqual(self.result["missing_dependencies"], [])
        self.assertEqual(self.result["conflicts"], [["db.service", "legacy.service"]])
        self.assertFalse(self.result["has_cycle"])
        self.assertEqual(self.result["cycle_nodes"], [])
        self.assertEqual(
            self.result["boot_order"],
            ["db.service", "cache.service", "app@blue.service", "legacy.service"],
        )


class CycleFixtureTest(unittest.TestCase):
    def test_cycle_fixture_reports_scc_and_findings(self):
        rep = evaluate_case(load_fixture("cycle_systemd.json"))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertTrue(r["has_cycle"])
        self.assertEqual(r["boot_order"], [])
        # Only the alpha<->beta SCC is cyclic; gamma is a downstream node.
        self.assertEqual(r["cycle_nodes"], ["alpha.service", "beta.service"])
        self.assertEqual(r["conflicts"], [["alpha.service", "charlie.service"]])
        self.assertEqual(
            r["missing_dependencies"],
            [
                {
                    "unit": "charlie.service",
                    "relation": "Requires",
                    "target": "ghost.service",
                    "hard": True,
                }
            ],
        )


class EvaluateCaseSchemaTest(unittest.TestCase):
    def test_top_level_name_required(self):
        with self.assertRaises(UnitGraphError):
            evaluate_case({"operations": [{"op": "merge", "name": "a.service", "content": ""}]})
        with self.assertRaises(UnitGraphError):
            evaluate_case({"name": "  ", "operations": []})

    def test_operations_must_be_non_empty_list(self):
        with self.assertRaises(UnitGraphError):
            evaluate_case({"name": "c", "operations": []})
        with self.assertRaises(UnitGraphError):
            evaluate_case({"name": "c", "operations": None})

    def test_unknown_op_rejected(self):
        with self.assertRaises(UnitGraphError):
            evaluate_case({"name": "c", "operations": [{"op": "frobnicate"}]})

    def test_merge_op_requires_name_and_content(self):
        with self.assertRaises(UnitGraphError):
            evaluate_case({"name": "c", "operations": [{"op": "merge", "name": "a.service"}]})

    def test_merge_result_contract(self):
        rep = evaluate_case({
            "name": "merge-case",
            "operations": [{
                "op": "merge",
                "name": "web.service",
                "content": "[Unit]\nDescription=Web\n[Service]\nExecStart=/usr/bin/web\n",
                "dropins": None,
            }],
        })
        self.assertTrue(rep["valid"])
        result = rep["results"][0]
        self.assertEqual(result, {
            "op": "merge",
            "unit": "web.service",
            "sections": {
                "Service": {"ExecStart": ["/usr/bin/web"]},
                "Unit": {"Description": "Web"},
            },
        })

    def test_analyze_op_requires_units(self):
        with self.assertRaises(UnitGraphError):
            evaluate_case({"name": "c", "operations": [{"op": "analyze"}]})

    def test_payload_must_be_object(self):
        with self.assertRaises(UnitGraphError):
            evaluate_case("not-an-object")


class CliEntrypointTest(unittest.TestCase):
    def test_no_arguments_returns_exit_code_2(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = unitgraph_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", stderr.getvalue())

    def test_strict_fixture_cli_succeeds_and_reports_valid(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = unitgraph_check.main([str(FIXTURES / "strict_systemd.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(stdout.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["file"], "strict_systemd.json")
        self.assertTrue(reports[0]["valid"])
        self.assertIsNone(reports[0]["error"])
        self.assertEqual(reports[0]["results"][0]["conflicts"], [["db.service", "legacy.service"]])

    def test_invalid_case_cli_returns_exit_code_1_with_error(self):
        fd, path = tempfile.mkstemp(suffix=".json", prefix="ug-bad-")
        self.addCleanup(os.unlink, path)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"name": "bad", "operations": [{"op": "merge"}]}, fh)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = unitgraph_check.main([path])
        self.assertEqual(rc, 1)
        reports = json.loads(stdout.getvalue())
        self.assertEqual(reports[0]["valid"], False)
        self.assertIsNone(reports[0]["results"])
        self.assertTrue(reports[0]["error"])


if __name__ == "__main__":
    unittest.main()
