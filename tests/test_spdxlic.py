import json
import subprocess
import sys
import unittest
from pathlib import Path

from spdxlic import (
    SYNTAX_ERROR,
    UNKNOWN_EXCEPTION,
    UNKNOWN_LICENSE,
    And,
    License,
    Or,
    SpdxEngine,
    SpdxExpressionError,
    With,
    iter_atoms,
    render,
)

ROOT = Path(__file__).resolve().parent.parent


class TestLexerAndParser(unittest.TestCase):
    def setUp(self):
        self.eng = SpdxEngine()

    # -- precedence --------------------------------------------------------

    def test_or_lower_precedence_than_and(self):
        tree = self.eng.parse("MIT OR Apache-2.0 AND ISC")
        self.assertIsInstance(tree, Or)
        self.assertEqual(tree.children[0], License("MIT"))
        self.assertIsInstance(tree.children[1], And)

    def test_parentheses_override_precedence(self):
        tree = self.eng.parse("(MIT OR Apache-2.0) AND ISC")
        self.assertIsInstance(tree, And)
        self.assertIsInstance(tree.children[0], Or)
        self.assertEqual(tree.children[1], License("ISC"))

    def test_with_binds_tighter_than_and(self):
        tree = self.eng.parse(
            "GPL-2.0-only WITH Classpath-exception-2.0 AND MIT"
        )
        self.assertIsInstance(tree, And)
        self.assertIsInstance(tree.children[0], With)
        self.assertEqual(tree.children[0].exception, "Classpath-exception-2.0")

    def test_plus_binds_tighter_than_with(self):
        tree = self.eng.parse(
            "LGPL-2.1-or-later+ WITH LLVM-exception"
        )
        self.assertIsInstance(tree, With)
        self.assertTrue(tree.license.plus)
        self.assertEqual(tree.exception, "LLVM-exception")

    def test_keywords_and_ids_are_case_insensitive(self):
        tree = self.eng.parse("mit or APACHE-2.0")
        self.assertEqual(
            tree, Or((License("MIT"), License("Apache-2.0")))
        )

    # -- plus rules --------------------------------------------------------

    def test_plus_requires_no_space(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("GPL-2.0-only +")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_double_plus_rejected(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("GPL-2.0-only++")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_plus_on_parenthesized_expr_rejected(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("(MIT OR Apache-2.0)+")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_plus_on_licenseref_rejected(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("LicenseRef-Proprietary+")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_leading_plus_rejected(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("+ MIT")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    # -- WITH rules --------------------------------------------------------

    def test_with_on_parenthesized_expr_rejected(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("(MIT OR Apache-2.0) WITH Classpath-exception-2.0")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_with_requires_exception_on_right(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("MIT WITH")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_unknown_exception_code(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("MIT WITH No-Such-Exception")
        self.assertEqual(ctx.exception.code, UNKNOWN_EXCEPTION)

    def test_with_accepts_id_plus_left(self):
        tree = self.eng.parse(
            "GPL-2.0-only+ WITH Classpath-exception-2.0"
        )
        self.assertIsInstance(tree, With)
        self.assertTrue(tree.license.plus)

    # -- ids / refs --------------------------------------------------------

    def test_unknown_license_code(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("NoSuchLicense-1.0")
        self.assertEqual(ctx.exception.code, UNKNOWN_LICENSE)

    def test_licenseref_bypasses_catalogue_preserves_case(self):
        tree = self.eng.parse("LicenseRef-Proprietary-Code")
        self.assertEqual(tree, License("LicenseRef-Proprietary-Code"))

    def test_documentref_licenseref(self):
        tree = self.eng.parse(
            "DocumentRef-spdx-tool-1.2:LicenseRef-MIT-Style-2"
        )
        self.assertEqual(
            tree, License("DocumentRef-spdx-tool-1.2:LicenseRef-MIT-Style-2")
        )

    def test_malformed_licenseref_is_syntax_error(self):
        for bad in ("LicenseRef-", "LicenseRef-bad id", "DocumentRef-x:MIT"):
            with self.subTest(bad=bad):
                with self.assertRaises(SpdxExpressionError) as ctx:
                    self.eng.parse(bad)
                self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    # -- structural errors -------------------------------------------------

    def test_empty_and_whitespace_expression(self):
        for bad in ("", "   ", "\t\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(SpdxExpressionError) as ctx:
                    self.eng.parse(bad)
                self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_unmatched_parentheses(self):
        for bad in ("(MIT AND Apache-2.0", "MIT AND Apache-2.0)", "()",
                    "MIT OR (Apache-2.0 AND"):
            with self.subTest(bad=bad):
                with self.assertRaises(SpdxExpressionError) as ctx:
                    self.eng.parse(bad)
                self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_dangling_operators_and_bad_operands(self):
        for bad in ("MIT AND", "OR MIT", "MIT AND OR Apache-2.0",
                    "MIT Apache-2.0", "AND", "MIT WITH AND"):
            with self.subTest(bad=bad):
                with self.assertRaises(SpdxExpressionError) as ctx:
                    self.eng.parse(bad)
                self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_illegal_character(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("MIT @ Apache-2.0")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)

    def test_keyword_cannot_be_license_id(self):
        with self.assertRaises(SpdxExpressionError) as ctx:
            self.eng.parse("AND OR WITH")
        self.assertEqual(ctx.exception.code, SYNTAX_ERROR)


class TestNormalization(unittest.TestCase):
    def setUp(self):
        self.eng = SpdxEngine()

    def norm(self, expr):
        res = self.eng.normalize(expr)
        self.assertTrue(res["ok"], res)
        return res["canonical"]

    def test_basic_normalize(self):
        self.assertEqual(self.norm("mit and apache-2.0"), "Apache-2.0 AND MIT")

    def test_flatten_nested_same_operator(self):
        self.assertEqual(
            self.norm("MIT AND (Apache-2.0 AND ISC)"),
            "Apache-2.0 AND ISC AND MIT",
        )
        self.assertEqual(
            self.norm("MIT OR (Apache-2.0 OR ISC)"),
            "Apache-2.0 OR ISC OR MIT",
        )

    def test_dedup_and_sort(self):
        self.assertEqual(
            self.norm("MIT AND mit AND Apache-2.0"),
            "Apache-2.0 AND MIT",
        )

    def test_parenthesized_or_inside_and_keeps_brackets(self):
        self.assertEqual(
            self.norm("(MIT OR Apache-2.0) AND ISC"),
            "(Apache-2.0 OR MIT) AND ISC",
        )

    def test_or_at_top_level_drops_brackets(self):
        self.assertEqual(
            self.norm("(MIT OR Apache-2.0) OR ISC"),
            "Apache-2.0 OR ISC OR MIT",
        )

    def test_and_inside_or_needs_no_brackets(self):
        self.assertEqual(
            self.norm("(MIT AND Apache-2.0) OR ISC"),
            "Apache-2.0 AND MIT OR ISC",
        )

    def test_nested_mixed_parens_minimal(self):
        self.assertEqual(
            self.norm(
                "((mit OR Apache-2.0) AND (MIT OR apache-2.0)) AND bsd-3-clause"
            ),
            "(Apache-2.0 OR MIT) AND BSD-3-Clause",
        )

    def test_with_atom_and_plus_canonical(self):
        self.assertEqual(
            self.norm("gpl-2.0-only with classpath-exception-2.0"),
            "GPL-2.0-only WITH Classpath-exception-2.0",
        )
        self.assertEqual(self.norm("lgpl-2.1-or-later+"),
                         "LGPL-2.1-or-later+")

    def test_licenseref_preserved_and_sorted(self):
        self.assertEqual(
            self.norm("LicenseRef-B AND MIT AND LicenseRef-A"),
            "LicenseRef-A AND LicenseRef-B AND MIT",
        )

    def test_normalize_error_payload(self):
        res = self.eng.normalize("(MIT OR Apache-2.0) WITH Classpath-exception-2.0")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], SYNTAX_ERROR)
        self.assertIsNone(res["canonical"])

    def test_normalize_unknown_license(self):
        res = self.eng.normalize("NoSuchLicense-1.0 AND MIT")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], UNKNOWN_LICENSE)

    def test_render_idempotent(self):
        expr = "((MIT OR Apache-2.0) AND ISC) OR (BSD-3-Clause AND MIT)"
        once = self.norm(expr)
        twice = self.norm(once)
        self.assertEqual(once, twice)


class TestEvaluation(unittest.TestCase):
    def setUp(self):
        self.eng = SpdxEngine()

    def test_basic_evaluate_denied(self):
        res = self.eng.evaluate(
            "GPL-3.0-only AND MIT", denied=["GPL-3.0-only"]
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["compliant"])
        self.assertEqual(res["blocking"], ["GPL-3.0-only"])
        self.assertEqual(res["chosen"], [])

    def test_blacklist_mode_default_allows_unknown_to_blacklist_logic(self):
        res = self.eng.evaluate("MIT", denied=None)
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["MIT"])

    def test_or_branch_escapes_denied_license(self):
        res = self.eng.evaluate(
            "(GPL-3.0-only OR MIT) AND (Apache-2.0 OR MIT)",
            denied=["GPL-3.0-only"],
        )
        self.assertTrue(res["compliant"])
        # Minimum-cardinality choice: MIT satisfies both OR groups at once.
        self.assertEqual(res["chosen"], ["MIT"])

    def test_minimum_cardinality_across_distinct_groups(self):
        res = self.eng.evaluate(
            "(GPL-3.0-only OR MIT) AND (Apache-2.0 OR ISC)",
            denied=["GPL-3.0-only"],
        )
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["Apache-2.0", "MIT"])

    def test_tie_break_lexicographic(self):
        res = self.eng.evaluate("ISC OR MIT OR Apache-2.0")
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["Apache-2.0"])

    def test_and_forces_union_of_choices(self):
        res = self.eng.evaluate("MIT AND Apache-2.0 AND MIT")
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["Apache-2.0", "MIT"])

    def test_no_satisfying_assignment_lists_all_blocking(self):
        res = self.eng.evaluate(
            "GPL-3.0-only OR (GPL-2.0-only AND MIT)",
            denied=["GPL-3.0-only", "GPL-2.0-only"],
        )
        self.assertFalse(res["compliant"])
        self.assertEqual(
            res["blocking"], ["GPL-2.0-only", "GPL-3.0-only"]
        )

    def test_with_exception_exemption_wins_over_denied_base(self):
        res = self.eng.evaluate(
            "GPL-2.0-only WITH Classpath-exception-2.0",
            allowed=["MIT", "GPL-2.0-only WITH Classpath-exception-2.0"],
            denied=["GPL-2.0-only"],
        )
        self.assertTrue(res["compliant"])
        self.assertEqual(
            res["chosen"],
            ["GPL-2.0-only WITH Classpath-exception-2.0"],
        )

    def test_with_falls_back_to_base_denial(self):
        res = self.eng.evaluate(
            "GPL-2.0-only WITH Classpath-exception-2.0",
            denied=["GPL-2.0-only"],
        )
        self.assertFalse(res["compliant"])
        self.assertEqual(
            res["blocking"],
            ["GPL-2.0-only WITH Classpath-exception-2.0"],
        )

    def test_explicit_full_string_denial_overrides_allowlist(self):
        res = self.eng.evaluate(
            "GPL-2.0-only WITH Classpath-exception-2.0",
            allowed=["GPL-2.0-only WITH Classpath-exception-2.0"],
            denied=["GPL-2.0-only WITH Classpath-exception-2.0"],
        )
        self.assertFalse(res["compliant"])
        self.assertEqual(
            res["blocking"],
            ["GPL-2.0-only WITH Classpath-exception-2.0"],
        )

    def test_whitelist_mode_requires_allowed_hit(self):
        res = self.eng.evaluate(
            "MIT OR Apache-2.0", allowed=["MIT"]
        )
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["MIT"])
        blocked = self.eng.evaluate(
            "Apache-2.0 OR ISC", allowed=["MIT"]
        )
        self.assertFalse(blocked["compliant"])
        self.assertEqual(blocked["blocking"], ["Apache-2.0", "ISC"])

    def test_policy_entries_case_insensitive_and_with_canonicalized(self):
        res = self.eng.evaluate(
            "gpl-2.0-only with classpath-exception-2.0",
            allowed=["GPL-2.0-only WITH CLASSPATH-EXCEPTION-2.0"],
            denied=["gpl-2.0-only"],
        )
        self.assertTrue(res["compliant"])

    def test_plus_atom_policy_matching(self):
        res = self.eng.evaluate(
            "LGPL-2.1-or-later+ OR MIT", denied=["LGPL-2.1-or-later+"]
        )
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["MIT"])
        blocked = self.eng.evaluate(
            "LGPL-2.1-or-later+", denied=["LGPL-2.1-or-later+"]
        )
        self.assertFalse(blocked["compliant"])
        self.assertEqual(blocked["blocking"], ["LGPL-2.1-or-later+"])

    def test_licenseref_participates_in_solving(self):
        res = self.eng.evaluate(
            "LicenseRef-Proprietary OR MIT",
            allowed=["MIT"],
        )
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["MIT"])
        res2 = self.eng.evaluate(
            "LicenseRef-Proprietary OR MIT",
            allowed=["LicenseRef-Proprietary"],
        )
        self.assertTrue(res2["compliant"])
        self.assertEqual(res2["chosen"], ["LicenseRef-Proprietary"])

    def test_evaluate_parse_failure_payload(self):
        res = self.eng.evaluate("MIT AND")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], SYNTAX_ERROR)
        self.assertFalse(res["compliant"])
        self.assertEqual(res["chosen"], [])
        self.assertEqual(res["blocking"], [])

    def test_shared_atom_collapses_cardinality(self):
        # A AND (A OR B): A alone satisfies the whole expression.
        res = self.eng.evaluate("MIT AND (MIT OR ISC)")
        self.assertTrue(res["compliant"])
        self.assertEqual(res["chosen"], ["MIT"])

    def test_atom_enumeration_dedups(self):
        tree = self.eng.parse("MIT AND (MIT OR Apache-2.0)")
        atoms = sorted(render(a) for a in iter_atoms(tree))
        self.assertEqual(atoms, ["Apache-2.0", "MIT"])


class TestCustomCatalogues(unittest.TestCase):
    def test_custom_known_lists(self):
        eng = SpdxEngine(
            known_licenses=["Custom-1.0"],
            known_exceptions=["Custom-Exc-1.0"],
        )
        res = eng.normalize("custom-1.0 with custom-exc-1.0")
        self.assertTrue(res["ok"])
        self.assertEqual(
            res["canonical"], "Custom-1.0 WITH Custom-Exc-1.0"
        )
        bad = eng.normalize("MIT")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error_code"], UNKNOWN_LICENSE)


class TestCli(unittest.TestCase):
    def _run(self, *paths):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "spdxlic_check.py"), *paths],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        return proc.returncode, json.loads(proc.stdout)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "spdxlic_check.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)

    def test_fixture_reports(self):
        code, reports = self._run(
            str(ROOT / "fixtures" / "basic_spdxlic.json"),
            str(ROOT / "fixtures" / "strict_spdxlic.json"),
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(reports), 2)
        for report in reports:
            self.assertTrue(report["valid"], report)
            self.assertIsNone(report["error"])

        basic, strict = reports
        self.assertEqual(basic["name"], "basic_spdxlic")
        self.assertEqual(
            basic["results"][0]["canonical"], "Apache-2.0 AND MIT"
        )
        self.assertTrue(basic["results"][1]["compliant"])
        self.assertEqual(
            basic["results"][1]["chosen"], ["Apache-2.0", "MIT"]
        )

        self.assertEqual(strict["name"], "strict_spdxlic")
        r0, r1, r2, r3 = strict["results"]
        self.assertEqual(
            r0["canonical"], "(Apache-2.0 OR MIT) AND BSD-3-Clause"
        )
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["error_code"], SYNTAX_ERROR)
        self.assertTrue(r2["compliant"])
        self.assertEqual(r2["chosen"], ["MIT"])
        self.assertTrue(r3["compliant"])
        self.assertEqual(
            r3["chosen"],
            ["GPL-2.0-only WITH Classpath-exception-2.0"],
        )

    def test_invalid_payload_exit_1(self):
        bad_path = ROOT / "fixtures" / "_tmp_bad.json"
        bad_path.write_text(json.dumps({"name": "x", "operations": []}))
        try:
            code, reports = self._run(str(bad_path))
            self.assertEqual(code, 1)
            self.assertFalse(reports[0]["valid"])
        finally:
            bad_path.unlink()


if __name__ == "__main__":
    unittest.main()
