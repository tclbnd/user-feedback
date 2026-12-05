"""Boundary and GNU Make-semantics tests for the refactored makefilex planner."""

import unittest

from makefilex import plan_build


def plan(mf, targets=None, mtimes=None, overrides=None):
    return plan_build(mf, targets, mtimes, overrides)


class TestVariableEvaluation(unittest.TestCase):
    def test_lazy_equals_vs_immediate_colon_equals_timing(self):
        # Mirrors the strict fixture: C := $(A) freezes A's expansion while
        # B is still "early"; the later recursive B = late is visible to the
        # lazily expanded A.
        mf = (
            "A = $(B)\n"
            "B := early\n"
            "C := $(A)\n"
            "B = late\n"
        )
        res = plan(mf)
        self.assertTrue(res["ok"], res)
        self.assertEqual(
            res["variables"],
            {"A": "late", "B": "late", "C": "early"},
        )

    def test_question_mark_equals_protects_defined_empty_string(self):
        mf = "EMPTY :=\nEMPTY ?= fallback\n"
        res = plan(mf)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["variables"]["EMPTY"], "")

    def test_question_mark_equals_sets_undefined_variable(self):
        mf = "MAYBE ?= yes\n"
        res = plan(mf)
        self.assertEqual(res["variables"]["MAYBE"], "yes")

    def test_override_locks_variable_against_all_file_assignments(self):
        mf = (
            "CC := gcc\n"
            "CC = gcc-recursive\n"
            "CC ?= gcc-conditional\n"
            "app: main.c\n"
            "\t$(CC) $< -o $@\n"
        )
        res = plan(
            mf,
            ["app"],
            {"main.c": 100, "app": 200},  # app newer -> up to date, no recipe
            {"CC": "clang"},
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["variables"]["CC"], "clang")

        # Force a rebuild so the locked value is observed in the command.
        res2 = plan(
            mf,
            ["app"],
            {"main.c": 300, "app": 200},
            {"CC": "clang"},
        )
        self.assertEqual(len(res2["steps"]), 1)
        self.assertEqual(res2["steps"][0]["commands"], ["clang main.c -o app"])

    def test_override_protects_question_mark(self):
        mf = "X ?= from-file\napp: x\n\techo $(X)\n"
        res = plan(mf, ["app"], {"x": 1, "app": 0}, {"X": "cli"})
        self.assertEqual(res["variables"]["X"], "cli")
        # app mtime 0 < x 1 -> OUTDATED; command carries the override value.
        self.assertEqual(res["steps"][0]["commands"], ["echo cli"])

    def test_plus_equals_accumulates_recursive_and_immediate(self):
        mf = "SRC = a.c\nSRC += b.c\nCFLAGS := -O\nCFLAGS += -g\n"
        res = plan(mf)
        self.assertEqual(res["variables"]["SRC"], "a.c b.c")
        self.assertEqual(res["variables"]["CFLAGS"], "-O -g")

    def test_brace_reference_and_dollar_escape(self):
        mf = "V = hello\nMSG = ${V} world $$HOME\n"
        res = plan(mf)
        self.assertEqual(res["variables"]["MSG"], "hello world $HOME")

    def test_undefined_variable_expands_to_empty(self):
        mf = "app:\n\techo [$(NOPE)] [${MISSING}]\n"
        res = plan(mf, ["app"], {}, {})
        # app is missing from mtimes -> step emitted; refs expand empty.
        self.assertEqual(res["steps"][0]["commands"], ["echo [] []"])

    def test_nested_variable_reference(self):
        mf = "A = aa\nB = A\nX = $($(B))-done\n"
        res = plan(mf)
        self.assertEqual(res["variables"]["X"], "aa-done")


class TestOrderOnlyAndPhony(unittest.TestCase):
    def test_order_only_mtime_never_triggers_rebuild(self):
        mf = (
            "app: main.c | build\n"
            "\tgcc $< -o $@\n"
            "build:\n"
            "\tmkdir -p $@\n"
        )
        # build (order-only) has the newest mtime by far; main.c is older
        # than app and everything exists.
        mtimes = {"main.c": 100, "app": 200, "build": 999}
        res = plan(mf, ["app"], mtimes)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["up_to_date"], res)
        self.assertEqual(res["steps"], [])

    def test_order_only_directory_missing_is_built_but_does_not_force_target(self):
        mf = (
            "app: main.c | build\n"
            "\tgcc $< -o $@\n"
            "build:\n"
            "\tmkdir -p $@\n"
        )
        # build has no mtime -> its rule fires (MISSING); app stays fresh
        # because its regular prerequisite main.c (100) is older than app (200)
        # and order-only rebuilds do not propagate as DEP_REBUILT.
        res = plan(mf, ["app"], {"main.c": 100, "app": 200})
        self.assertTrue(res["ok"], res)
        self.assertEqual([s["target"] for s in res["steps"]], ["build"])
        self.assertEqual(res["steps"][0]["reason"], "MISSING")
        self.assertEqual(res["steps"][0]["commands"], ["mkdir -p build"])

    def test_phony_target_always_rebuilt_with_phony_reason(self):
        mf = ".PHONY: clean\nclean:\n\trm -f *.o\n"
        res = plan(mf, ["clean"], {})
        self.assertEqual(res["ok"], True)
        self.assertEqual(len(res["steps"]), 1)
        step = res["steps"][0]
        self.assertEqual(step["target"], "clean")
        self.assertEqual(step["reason"], "PHONY")
        self.assertEqual(step["commands"], ["rm -f *.o"])

    def test_phony_reason_wins_over_existing_mtime(self):
        mf = ".PHONY: all\nall:\n\techo hi\n"
        res = plan(mf, ["all"], {"all": 12345})
        self.assertEqual(res["steps"][0]["reason"], "PHONY")

    def test_phony_dependency_rebuilt_marks_parent_dep_rebuilt(self):
        mf = ".PHONY: clean\nall: clean\n\techo all\nclean:\n\trm -f x\n"
        # `all` exists on disk (mtime 100) so MISSING does not take priority;
        # its phony prerequisite `clean` is rebuilt -> DEP_REBUILT.
        res = plan(mf, ["all"], {"all": 100})
        self.assertEqual([(s["target"], s["reason"]) for s in res["steps"]],
                         [("clean", "PHONY"), ("all", "DEP_REBUILT")])

    def test_missing_parent_takes_priority_over_dep_rebuilt(self):
        # README priority: MISSING outranks DEP_REBUILT.
        mf = ".PHONY: clean\nall: clean\n\techo all\nclean:\n\trm -f x\n"
        res = plan(mf, ["all"], {})
        self.assertEqual([(s["target"], s["reason"]) for s in res["steps"]],
                         [("clean", "PHONY"), ("all", "MISSING")])


class TestPatternRules(unittest.TestCase):
    def test_pattern_rule_matches_and_stem_expansion(self):
        mf = "%.o: %.c\n\tgcc -c $< -o $@ # stem=$*\n"
        mtimes = {"a.c": 100, "a.o": 200, "b.c": 300, "b.o": 200}
        res = plan(mf, ["a.o", "b.o"], mtimes)
        self.assertTrue(res["ok"], res)
        self.assertEqual([s["target"] for s in res["steps"]], ["b.o"])
        step = res["steps"][0]
        self.assertEqual(step["reason"], "OUTDATED")
        self.assertEqual(step["commands"], ["gcc -c b.c -o b.o # stem=b"])

    def test_pattern_rule_order_only(self):
        mf = "%.o: %.c | dir\n\tgcc -c $< -o $@\ndir:\n\tmkdir $@\n"
        # dir newest but order-only -> a.o up to date despite dir=999.
        res = plan(mf, ["a.o"], {"a.c": 100, "a.o": 200, "dir": 999})
        self.assertTrue(res["up_to_date"], res)

    def test_first_declaration_order_pattern_with_satisfiable_prereqs(self):
        mf = (
            "%.o: %.c\n"
            "\techo c-rule $*\n"
            "%.o: %.s\n"
            "\techo s-rule $*\n"
        )
        # x.c exists -> first pattern is satisfiable and wins.
        res = plan(mf, ["x.o"], {"x.c": 100})
        self.assertEqual(res["steps"][0]["commands"], ["echo c-rule x"])

    def test_skip_pattern_whose_prerequisites_cannot_be_satisfied(self):
        mf = (
            "%.o: %.c\n"
            "\techo c-rule $*\n"
            "%.o: %.s\n"
            "\techo s-rule $*\n"
        )
        # No x.c anywhere; x.s exists -> second pattern is the first
        # satisfiable one.
        res = plan(mf, ["x.o"], {"x.s": 100})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["steps"][0]["commands"], ["echo s-rule x"])

    def test_explicit_rule_takes_precedence_over_pattern(self):
        mf = (
            "x.o: x.c\n"
            "\techo explicit\n"
            "%.o: %.c\n"
            "\techo pattern $*\n"
        )
        res = plan(mf, ["x.o"], {"x.c": 300, "x.o": 100})
        self.assertEqual(res["steps"][0]["commands"], ["echo explicit"])


class TestAutomaticVariables(unittest.TestCase):
    MF = (
        "app: old.o new.o fresh.o new.o\n"
        "\tprintf 'at=$@ lt=$< carets=$^ plus=$+ question=[$?] star=[$*]\\n'\n"
        "new.o: new.c\n"
        "\tgcc -c $< -o $@\n"
    )

    def test_caret_plus_question_and_star(self):
        mtimes = {
            "app": 200,
            "old.o": 100,      # older than app, source absent but file exists
            "new.o": 100,      # rebuilt because new.c (400) is newer
            "new.c": 400,
            "fresh.o": 250,    # newer than app
        }
        res = plan(self.MF, ["app"], mtimes)
        self.assertTrue(res["ok"], res)
        targets = [s["target"] for s in res["steps"]]
        self.assertEqual(targets, ["new.o", "app"])
        app_cmd = res["steps"][-1]["commands"][0]
        self.assertIn("at=app", app_cmd)
        self.assertIn("lt=old.o", app_cmd)          # first regular dep
        self.assertIn("carets=old.o new.o fresh.o", app_cmd)  # dedup
        self.assertIn("plus=old.o new.o fresh.o new.o", app_cmd)  # order+dups
        self.assertIn("question=[new.o fresh.o]", app_cmd)  # rebuilt + newer, dedup
        self.assertIn("star=[]", app_cmd)            # explicit rule -> empty stem

    def test_dollar_dollar_passes_through(self):
        mf = "app:\n\techo cost $$5 and $$HOME\n"
        res = plan(mf, ["app"], {})
        self.assertEqual(res["steps"][0]["commands"],
                         ["echo cost $5 and $HOME"])

    def test_lt_skips_order_only_prerequisite(self):
        mf = "app: regular.o | orderdir\n\techo first=$<\n"
        res = plan(mf, ["app"], {"regular.o": 300, "app": 100, "orderdir": 999})
        self.assertEqual(res["steps"][0]["commands"], ["echo first=regular.o"])

    def test_caret_dedup_preserves_order(self):
        mf = "app: b.o a.o b.o c.o\n\techo $^\n"
        res = plan(mf, ["app"], {"b.o": 1, "a.o": 1, "c.o": 1, "app": 0})
        self.assertEqual(res["steps"][0]["commands"], ["echo b.o a.o c.o"])


class TestReasonsAndOrdering(unittest.TestCase):
    def test_missing_reason_for_absent_target(self):
        mf = "app: main.c\n\tgcc $< -o $@\n"
        res = plan(mf, ["app"], {"main.c": 100})
        self.assertEqual(res["steps"][0]["reason"], "MISSING")

    def test_outdated_reason_for_newer_prerequisite(self):
        mf = "app: main.c\n\tgcc $< -o $@\n"
        res = plan(mf, ["app"], {"main.c": 300, "app": 200})
        self.assertEqual(res["steps"][0]["reason"], "OUTDATED")

    def test_equal_mtimes_are_up_to_date(self):
        mf = "app: main.c\n\tgcc $< -o $@\n"
        res = plan(mf, ["app"], {"main.c": 200, "app": 200})
        self.assertTrue(res["up_to_date"])
        self.assertEqual(res["steps"], [])

    def test_postorder_and_each_target_once(self):
        mf = (
            "app: lib.a\n"
            "\tlink\n"
            "lib.a: a.o b.o\n"
            "\tar rcs $@ $^\n"
            "a.o: a.c\n"
            "\tcc -c $< -o $@\n"
            "b.o: b.c\n"
            "\tcc -c $< -o $@\n"
        )
        mtimes = {"a.c": 300, "a.o": 100, "b.c": 300, "b.o": 100,
                  "lib.a": 100, "app": 100}
        res = plan(mf, ["app"], mtimes)
        self.assertEqual([s["target"] for s in res["steps"]],
                         ["a.o", "b.o", "lib.a", "app"])
        self.assertEqual(len({s["target"] for s in res["steps"]}), 4)

    def test_multiple_requested_targets_share_subgraph_once(self):
        mf = "a: common\n\techo a\nb: common\n\techo b\ncommon:\n\techo common\n"
        res = plan(mf, ["a", "b"], {})
        self.assertEqual([s["target"] for s in res["steps"]],
                         ["common", "a", "b"])


class TestParsingFeatures(unittest.TestCase):
    def test_backslash_continuation_for_assignment_and_rule(self):
        mf = (
            "SRCS = a.c \\\n"
            "       b.c\n"
            "app: $(SRCS) main.h \\\n"
            "       | build\n"
            "\t$(CC) $^ -o $@\n"
            "build:\n"
            "\tmkdir $@\n"
        )
        mtimes = {"a.c": 100, "b.c": 100, "main.h": 100,
                  "app": 50, "build": 999}
        res = plan(mf, ["app"], mtimes, {"CC": "cc"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["variables"]["SRCS"].split(), ["a.c", "b.c"])
        # Continued rule line keeps the order-only separator and the newest
        # order-only mtime (build=999) must not matter.
        self.assertEqual([s["target"] for s in res["steps"]], ["app"])
        self.assertEqual(res["steps"][0]["reason"], "OUTDATED")
        self.assertEqual(res["steps"][0]["commands"],
                         ["cc a.c b.c main.h -o app"])

    def test_crlf_line_endings(self):
        mf = "CC := gcc\r\napp: a.c\r\n\t$(CC) -c $< -o $@\r\n"
        res = plan(mf, ["app"], {"a.c": 300, "app": 100})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["steps"][0]["commands"],
                         ["gcc -c a.c -o app"])

    def test_inline_comment_stripped_from_assignment_and_rule(self):
        mf = (
            "CC := gcc # the compiler\n"
            "app: main.c # main source\n"
            "\t$(CC) $< -o $@\n"
        )
        res = plan(mf, ["app"], {"main.c": 300, "app": 100})
        self.assertEqual(res["variables"]["CC"], "gcc")
        self.assertEqual(res["steps"][0]["commands"],
                         ["gcc main.c -o app"])


class TestErrorCodes(unittest.TestCase):
    def assertError(self, res, code):
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], code)
        self.assertEqual(res["variables"], {})
        self.assertFalse(res["up_to_date"])
        self.assertEqual(res["steps"], [])

    def test_unclosed_paren_ref_in_variable(self):
        res = plan("X = $(BROKEN\n")
        self.assertError(res, "UNCLOSED_VAR_REF")

    def test_unclosed_brace_ref_in_recipe(self):
        mf = "app:\n\techo ${BROKEN\n"
        res = plan(mf, ["app"], {})
        self.assertError(res, "UNCLOSED_VAR_REF")

    def test_recursive_variable_loop_mutual(self):
        res = plan("A = $(B)\nB = $(A)\n")
        self.assertError(res, "RECURSIVE_VAR_LOOP")

    def test_recursive_variable_self_loop(self):
        res = plan("X = $(X)\n")
        self.assertError(res, "RECURSIVE_VAR_LOOP")

    def test_cyclic_dependency(self):
        mf = "a: b\nb: a\n"
        res = plan(mf, ["a"], {})
        self.assertError(res, "CYCLIC_DEPENDENCY")

    def test_orphan_recipe(self):
        res = plan("\techo orphan\n")
        self.assertError(res, "ORPHAN_RECIPE")

    def test_missing_dependency(self):
        mf = "app: ghost.c\n\tgcc $< -o $@\n"
        res = plan(mf, ["app"], {"app": 100})
        self.assertError(res, "MISSING_DEPENDENCY")

    def test_unknown_target(self):
        res = plan("app:\n\techo hi\n", ["ghost"], {})
        self.assertError(res, "UNKNOWN_TARGET")

    def test_syntax_error_unparseable_line(self):
        res = plan("this is plainly not a makefile line\n")
        self.assertError(res, "SYNTAX_ERROR")

    def test_syntax_error_empty_assignment_name(self):
        res = plan("= value\n")
        self.assertError(res, "SYNTAX_ERROR")

    def test_error_in_one_operation_does_not_affect_others_via_run(self):
        from makefilex import run_operations

        results = run_operations([
            {"op": "plan", "makefile": "good:\n\techo ok\n", "targets": ["good"]},
            {"op": "plan", "makefile": "a: b\nb: a\n", "targets": ["a"]},
        ])
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[1]["error_code"], "CYCLIC_DEPENDENCY")


class TestFixtureContracts(unittest.TestCase):
    """Lock the verified behaviour of the shipped fixtures."""

    def test_basic_fixture_plan(self):
        import json
        from pathlib import Path

        payload = json.loads(
            (Path(__file__).resolve().parent.parent
             / "fixtures" / "basic_makefilex.json").read_text(encoding="utf-8")
        )
        op = payload["operations"][0]
        res = plan_build(op["makefile"], op.get("targets"),
                         op.get("fs_mtimes"), op.get("overrides"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["variables"], {"CC": "gcc"})
        self.assertEqual([s["target"] for s in res["steps"]], ["main.o", "app"])
        self.assertEqual(res["steps"][0]["commands"],
                         ["gcc -c main.c -o main.o"])
        self.assertEqual(res["steps"][1]["commands"],
                         ["gcc main.o -o app"])

    def test_strict_fixture_plan(self):
        import json
        from pathlib import Path

        payload = json.loads(
            (Path(__file__).resolve().parent.parent
             / "fixtures" / "strict_makefilex.json").read_text(encoding="utf-8")
        )
        op = payload["operations"][0]
        res = plan_build(op["makefile"], op.get("targets"),
                         op.get("fs_mtimes"), op.get("overrides"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(
            res["variables"],
            {"A": "late", "B": "late", "C": "early",
             "CC": "clang", "EMPTY": ""},
        )
        self.assertEqual(
            [(s["target"], s["reason"]) for s in res["steps"]],
            [("b.o", "OUTDATED"),
             ("build/app", "DEP_REBUILT"),
             ("all", "PHONY")],
        )
        self.assertEqual(
            res["steps"][0]["commands"],
            ["clang -DVAL=late -DOLD=early -c b.c -o b.o"],
        )
        self.assertEqual(
            res["steps"][1]["commands"],
            ["clang a.o b.o a.o -o build/app "
             "# dedup: a.o b.o stem: dollar:$HOME"],
        )
        self.assertEqual(res["steps"][2]["commands"], [])
        self.assertFalse(res["up_to_date"])


if __name__ == "__main__":
    unittest.main()
