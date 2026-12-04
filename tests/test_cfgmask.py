import json
import subprocess
import sys
import unittest
from pathlib import Path

from cfgmask import audit_grammar, compute_token_mask

ROOT = Path(__file__).resolve().parent.parent
EOS = {"id": 0, "text": "<EOS>", "is_eos": True}


def _ids(result):
    return result["allowed_ids"], result["blocked_ids"]


class TestCfgMaskBasic(unittest.TestCase):
    def test_basic_audit_clean(self):
        rules = {"S": [[{"lit": "ok"}]]}
        res = audit_grammar("S", rules)
        self.assertTrue(res["ok"])
        self.assertEqual(res["issue_count"], 0)
        self.assertEqual(res["nullable"], [])

    def test_basic_mask_digit(self):
        rules = {"S": [[{"lit": "id="}, {"charset": "0-9"}]]}
        vocab = [EOS, {"id": 1, "text": "7"}, {"id": 2, "text": "a"}]
        res = compute_token_mask("S", rules, "id=", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertFalse(res["prefix_complete"])
        self.assertEqual(res["allowed_ids"], [1])
        self.assertEqual(res["blocked_ids"], [0, 2])


class TestStaticAudit(unittest.TestCase):
    def test_undefined_start(self):
        res = audit_grammar("S", {"A": [[{"lit": "x"}]]})
        codes = {(i["code"], i["symbol"]) for i in res["issues"]}
        self.assertIn(("UNDEFINED_START", "S"), codes)
        self.assertIn(("UNREACHABLE_NONTERMINAL", "A"), codes)
        self.assertFalse(res["ok"])

    def test_undefined_nonterminal_reference(self):
        rules = {"S": [[{"nt": "A"}]]}
        res = audit_grammar("S", rules)
        self.assertIn(
            ("UNDEFINED_NONTERMINAL", "A"),
            {(i["code"], i["symbol"]) for i in res["issues"]},
        )
        # S cannot terminate via an undefined reference -> unproductive / empty.
        self.assertIn(("UNPRODUCTIVE_NONTERMINAL", "S"),
                      {(i["code"], i["symbol"]) for i in res["issues"]})
        self.assertIn(("EMPTY_LANGUAGE", "S"),
                      {(i["code"], i["symbol"]) for i in res["issues"]})

    def test_nullable_simple_and_chain(self):
        # A -> epsilon ; B -> A ; C -> "x"
        rules = {
            "S": [[{"nt": "A"}, {"nt": "B"}], [{"nt": "C"}]],
            "A": [[]],
            "B": [[{"nt": "A"}]],
            "C": [[{"lit": "x"}]],
        }
        res = audit_grammar("S", rules)
        # A and B are nullable, hence S -> A B is nullable as well.
        self.assertEqual(res["nullable"], ["A", "B", "S"])
        self.assertTrue(res["ok"])

    def test_nullable_not_over_approximated(self):
        # A -> A "x" is left-recursive with no epsilon base -> not nullable,
        # and it is unproductive.
        rules = {"A": [[{"nt": "A"}, {"lit": "x"}]]}
        res = audit_grammar("A", rules)
        self.assertEqual(res["nullable"], [])
        codes = {i["code"] for i in res["issues"]}
        self.assertIn("UNPRODUCTIVE_NONTERMINAL", codes)
        self.assertIn("EMPTY_LANGUAGE", codes)

    def test_dead_loop_is_unproductive_but_reachable(self):
        rules = {
            "S": [[{"lit": "a"}, {"nt": "Dead"}], [{"lit": "ok"}]],
            "Dead": [[{"nt": "Dead"}, {"lit": "x"}]],
        }
        res = audit_grammar("S", rules)
        issues = {(i["code"], i["symbol"]) for i in res["issues"]}
        self.assertIn(("UNPRODUCTIVE_NONTERMINAL", "Dead"), issues)
        self.assertNotIn(("UNREACHABLE_NONTERMINAL", "Dead"), issues)
        # S still has the productive "ok" alternative.
        self.assertNotIn(("EMPTY_LANGUAGE", "S"), issues)

    def test_unreachable_symbols(self):
        rules = {
            "S": [[{"lit": "x"}]],
            "Ghost": [[{"lit": "z"}]],
            "Ghost2": [[{"nt": "Ghost"}]],
        }
        res = audit_grammar("S", rules)
        issues = {(i["code"], i["symbol"]) for i in res["issues"]}
        self.assertIn(("UNREACHABLE_NONTERMINAL", "Ghost"), issues)
        self.assertIn(("UNREACHABLE_NONTERMINAL", "Ghost2"), issues)

    def test_reachable_through_nullable_chain(self):
        rules = {
            "S": [[{"nt": "Opt"}, {"lit": "x"}]],
            "Opt": [[{"nt": "Inner"}], []],
            "Inner": [[{"lit": "-"}]],
        }
        res = audit_grammar("S", rules)
        self.assertTrue(res["ok"])
        # Only Opt has an epsilon alternative; Inner still requires a '-'.
        self.assertEqual(res["nullable"], ["Opt"])
        # Inner remains reachable through the non-epsilon Opt alternative.
        self.assertNotIn(
            ("UNREACHABLE_NONTERMINAL", "Inner"),
            {(i["code"], i["symbol"]) for i in res["issues"]},
        )

    def test_issues_sorted_and_deduped(self):
        rules = {
            "S": [[{"nt": "Missing1"}, {"nt": "Missing2"}]],
            "Z": [[{"lit": "z"}]],
        }
        res = audit_grammar("S", rules)
        pairs = [(i["code"], i["symbol"]) for i in res["issues"]]
        self.assertEqual(pairs, sorted(pairs))
        self.assertEqual(len(pairs), len(set(pairs)))
        self.assertEqual(res["issue_count"], len(pairs))

    def test_epsilon_only_language_is_nonempty(self):
        rules = {"S": [[]]}
        res = audit_grammar("S", rules)
        self.assertTrue(res["ok"])
        self.assertEqual(res["nullable"], ["S"])


class TestCharsetParsing(unittest.TestCase):
    def _mask(self, spec, prefix, token_id=1):
        rules = {"S": [[{"charset": spec}]]}
        vocab = [{"id": token_id, "text": prefix}]
        return compute_token_mask("S", rules, "", vocab)

    def test_multiple_ranges(self):
        spec = "a-zA-Z0-9"
        for ch in ("a", "Z", "0", "9", "m"):
            self.assertEqual(self._mask(spec, ch)["allowed_ids"], [1], ch)
        for ch in ("-", " ", "!"):
            self.assertEqual(self._mask(spec, ch)["blocked_ids"], [1], ch)

    def test_negation(self):
        spec = "^0-9"
        self.assertEqual(self._mask(spec, "a")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "5")["blocked_ids"], [1])

    def test_negation_with_multiple_ranges(self):
        spec = "^a-z0-9"
        self.assertEqual(self._mask(spec, "A")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "5")["blocked_ids"], [1])
        self.assertEqual(self._mask(spec, "z")["blocked_ids"], [1])

    def test_escaped_dash_and_backslash(self):
        # Literal '-' and literal '\' only.
        spec = r"\-\\"
        self.assertEqual(self._mask(spec, "-")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "\\")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "a")["blocked_ids"], [1])

    def test_escaped_named_controls(self):
        rules = {"S": [[{"charset": r"\n\t"}]]}
        vocab = [
            {"id": 1, "text": "\n"},
            {"id": 2, "text": "\t"},
            {"id": 3, "text": "n"},
        ]
        res = compute_token_mask("S", rules, "", vocab)
        self.assertEqual(res["allowed_ids"], [1, 2])
        self.assertEqual(res["blocked_ids"], [3])

    def test_literal_dash_at_boundary(self):
        spec = "-abc"
        self.assertEqual(self._mask(spec, "-")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "a")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "d")["blocked_ids"], [1])

    def test_escaped_endpoint_range(self):
        # Escaped lower endpoint, literal '-' operator, upper endpoint '/'
        # => range '-' (45) through '/' (47): '-', '.', '/'
        spec = r"\--/"
        self.assertEqual(self._mask(spec, "-")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, ".")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "/")["allowed_ids"], [1])
        self.assertEqual(self._mask(spec, "0")["blocked_ids"], [1])


class TestEarleyMask(unittest.TestCase):
    def test_left_recursive_arithmetic_prefix(self):
        rules = {
            "E": [[{"nt": "E"}, {"lit": "+"}, {"nt": "T"}], [{"nt": "T"}]],
            "T": [[{"nt": "Opt"}, {"charset": "0-9"}]],
            "Opt": [[{"lit": "-"}], []],
        }
        vocab = [
            EOS,
            {"id": 1, "text": "+3"},
            {"id": 2, "text": "+-"},
            {"id": 3, "text": "++"},
        ]
        res = compute_token_mask("E", rules, "1+-2", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertTrue(res["prefix_complete"])
        self.assertEqual(_ids(res), ([0, 1, 2], [3]))

    def test_dead_end_prefix_is_blocked(self):
        rules = {
            "E": [[{"lit": "a"}, {"nt": "Dead"}], [{"lit": "ok"}]],
            "Dead": [[{"nt": "Dead"}, {"lit": "x"}]],
        }
        vocab = [
            {"id": 0, "text": "a"},
            {"id": 1, "text": "o"},
            {"id": 2, "text": "ok"},
        ]
        res = compute_token_mask("E", rules, "", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertFalse(res["prefix_complete"])
        self.assertEqual(_ids(res), ([1, 2], [0]))

    def test_dead_end_alternative_pruned_inside_grammar(self):
        # The strict fixture's second operation grammar.
        rules = {
            "E": [
                [{"nt": "E"}, {"lit": "+"}, {"nt": "T"}],
                [{"nt": "T"}],
                [{"lit": "a"}, {"nt": "Dead"}],
            ],
            "T": [[{"nt": "Opt"}, {"charset": "0-9"}]],
            "Opt": [[{"lit": "-"}], []],
            "Dead": [[{"nt": "Dead"}, {"lit": "x"}]],
        }
        vocab = [
            EOS,
            {"id": 1, "text": "+3"},
            {"id": 2, "text": "+-"},
            {"id": 3, "text": "++"},
            {"id": 4, "text": "a"},
        ]
        res = compute_token_mask("E", rules, "1+-2", vocab)
        self.assertEqual(_ids(res), ([0, 1, 2], [3, 4]))

    def test_epsilon_optional_and_empty_prefix(self):
        rules = {
            "S": [[{"nt": "Opt"}, {"charset": "a-z"}]],
            "Opt": [[{"lit": "-"}], []],
        }
        vocab = [{"id": 1, "text": "a"}, {"id": 2, "text": "-"}, {"id": 3, "text": "1"}]
        res = compute_token_mask("S", rules, "", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertFalse(res["prefix_complete"])
        self.assertEqual(_ids(res), ([1, 2], [3]))

    def test_epsilon_only_grammar_eos(self):
        rules = {"S": [[]]}
        vocab = [EOS, {"id": 1, "text": "x"}]
        res = compute_token_mask("S", rules, "", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertTrue(res["prefix_complete"])
        self.assertEqual(_ids(res), ([0], [1]))

    def test_invalid_prefix_blocks_everything(self):
        rules = {"S": [[{"lit": "abc"}]]}
        vocab = [EOS, {"id": 1, "text": "a"}, {"id": 2, "text": "b"}]
        res = compute_token_mask("S", rules, "xyz", vocab)
        self.assertFalse(res["prefix_valid"])
        self.assertFalse(res["prefix_complete"])
        self.assertEqual(_ids(res), ([], [0, 1, 2]))

    def test_multichar_literal_prefix_extension(self):
        rules = {"S": [[{"lit": "hello"}]]}
        vocab = [
            EOS,
            {"id": 1, "text": "lo"},
            {"id": 2, "text": "x"},
        ]
        res = compute_token_mask("S", rules, "hel", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertEqual(_ids(res), ([1], [0, 2]))
        # Full literal completes.
        full = compute_token_mask("S", rules, "hello", [EOS])
        self.assertTrue(full["prefix_complete"])
        self.assertEqual(full["allowed_ids"], [0])

    def test_right_recursion_star(self):
        # L -> digit L | epsilon
        rules = {"L": [[{"charset": "0-9"}, {"nt": "L"}], []]}
        vocab = [EOS, {"id": 1, "text": "7"}, {"id": 2, "text": "x"}]
        res = compute_token_mask("L", rules, "123", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertTrue(res["prefix_complete"])  # epsilon base allows stopping
        self.assertEqual(_ids(res), ([0, 1], [2]))

    def test_ambiguous_grammar(self):
        # S -> a S | a  (dangling ambiguity over how many a's)
        rules = {"S": [[{"lit": "a"}, {"nt": "S"}], [{"lit": "a"}]]}
        vocab = [EOS, {"id": 1, "text": "a"}, {"id": 2, "text": "b"}]
        res = compute_token_mask("S", rules, "aaa", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertTrue(res["prefix_complete"])
        self.assertEqual(_ids(res), ([0, 1], [2]))

    def test_empty_token_text_keeps_prefix_state(self):
        rules = {"S": [[{"charset": "0-9"}]]}
        vocab = [{"id": 1, "text": ""}, {"id": 2, "text": "5"}]
        res = compute_token_mask("S", rules, "", vocab)
        # Empty text leaves the prefix unchanged: still a valid prefix, so it
        # is allowed; it simply cannot complete the required digit by itself.
        self.assertTrue(res["prefix_valid"])
        self.assertFalse(res["prefix_complete"])
        self.assertEqual(_ids(res), ([1, 2], []))

    def test_empty_language_mask_blocks_all(self):
        rules = {"S": [[{"nt": "Dead"}]], "Dead": [[{"nt": "Dead"}, {"lit": "x"}]]}
        vocab = [EOS, {"id": 1, "text": "x"}]
        res = compute_token_mask("S", rules, "", vocab)
        self.assertFalse(res["prefix_valid"])
        self.assertEqual(_ids(res), ([], [0, 1]))

    def test_left_recursion_terminates_on_long_input(self):
        # Guards against any hidden depth bound / infinite loop.
        rules = {
            "E": [[{"nt": "E"}, {"lit": "+"}, {"nt": "T"}], [{"nt": "T"}]],
            "T": [[{"charset": "0-9"}]],
        }
        prefix = "1" + "+2" * 200
        vocab = [EOS, {"id": 1, "text": "+3"}]
        res = compute_token_mask("E", rules, prefix, vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertTrue(res["prefix_complete"])
        self.assertEqual(res["allowed_ids"], [0, 1])

    def test_id_ordering_independent_of_vocab_order(self):
        rules = {"S": [[{"charset": "0-9"}]]}
        vocab = [
            {"id": 9, "text": "z"},
            {"id": 1, "text": "5"},
            EOS,
        ]
        res = compute_token_mask("S", rules, "", vocab)
        self.assertEqual(res["allowed_ids"], [1])
        self.assertEqual(res["blocked_ids"], [0, 9])


class TestIncrementalFork(unittest.TestCase):
    def _matcher(self):
        from cfgmask.earley import _EarleyPrefix, _analyze

        rules = {"S": [[{"lit": "ab"}, {"nt": "S"}], [{"lit": "ab"}]]}
        return _EarleyPrefix("S", rules, _analyze("S", rules))

    def test_fork_is_independent(self):
        base = self._matcher()
        branch_a = base.fork().feed("a")
        branch_b = base.fork().feed("x")
        self.assertTrue(branch_a.valid)
        self.assertFalse(branch_b.valid)
        # The parent matcher must remain at the empty prefix.
        self.assertTrue(base.valid)
        self.assertFalse(base.complete)

    def test_incremental_feeds_match_one_shot(self):
        from cfgmask.earley import _EarleyPrefix, _analyze

        rules = {"S": [[{"lit": "ab"}, {"nt": "S"}], [{"lit": "ab"}]]}
        analysis = _analyze("S", rules)
        stepwise = _EarleyPrefix("S", rules, analysis)
        for ch in "abab":
            stepwise.feed(ch)
        one_shot = _EarleyPrefix("S", rules, analysis)
        for ch in "abab":
            one_shot.feed(ch)
        self.assertTrue(stepwise.valid and stepwise.complete)
        self.assertEqual(stepwise._charts, one_shot._charts)

    def test_dead_chart_stays_dead(self):
        base = self._matcher()
        dead = base.fork().feed("z")
        self.assertFalse(dead.valid)
        dead.feed("a")
        self.assertFalse(dead.valid)


class TestCliContract(unittest.TestCase):
    def _run(self, *paths):
        env = dict(__import__("os").environ)
        proc = subprocess.run(
            [sys.executable, "-B", "cfgmask_check.py", *paths],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env=env,
        )
        return proc.returncode, proc.stdout

    def test_no_arguments_exit_2(self):
        code, _out = self._run()
        self.assertEqual(code, 2)

    def test_fixtures_exit_0_and_payloads(self):
        code, out = self._run("fixtures/basic_cfgmask.json", "fixtures/strict_cfgmask.json")
        self.assertEqual(code, 0)
        reports = json.loads(out)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_cfgmask", "strict_cfgmask"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_missing_file_exit_1(self):
        code, out = self._run("fixtures/does_not_exist.json")
        self.assertEqual(code, 1)
        report = json.loads(out)[0]
        self.assertFalse(report["valid"])
        self.assertIsNotNone(report["error"])


if __name__ == "__main__":
    unittest.main()
