import json
import unittest
from pathlib import Path

from patchapply import evaluate_case, split_doc, join_doc

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
NO_NEWLINE = chr(92) + " No newline at end of file"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def apply(files, patch, **options):
    return evaluate_case({"name": "t", "files": files, "patch": patch, "options": options})


class BasicPatchTest(unittest.TestCase):
    def test_modify_and_create(self):
        rep = load("basic_patchapply.json")
        self.assertTrue(rep["applied"])
        self.assertIn('    return {"status": 200, "body": body}\n', rep["files"]["src/app.py"])
        self.assertEqual(rep["files"]["docs/notes.md"], "# Notes\nhandler returns a response object\n")
        self.assertEqual([h["offset"] for h in rep["hunks"]], [0, 0])

    def test_delete_file(self):
        patch = "--- a/a.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
        rep = apply({"a.txt": "old\n"}, patch)
        self.assertTrue(rep["applied"])
        self.assertEqual(rep["files"], {})


class StrictFixtureTest(unittest.TestCase):
    def test_strict_fixture_full_contract(self):
        rep = load("strict_patchapply.json")
        self.assertTrue(rep["valid"])
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertIsNone(rep["error_code"])
        self.assertIsNone(rep["failed_at"])
        files = rep["files"]
        # Multi-hunk file: cumulative shifts yield offset 3 for every hunk.
        self.assertEqual(
            files["src/server.py"],
            "x0\nx1\nx2\ns1\ns2\ns3\nn1\nn2\nn3\nn4\ns4\ns5\ns6\ns7\ns8\ns9\n"
            "s10\ns11\nS12\ns13\ns14\ns15\ns16\ns17\ns18\nS19\ns20\n",
        )
        self.assertEqual(
            [h["offset"] for h in rep["hunks"] if h["path"] == "src/server.py"],
            [3, 3, 3],
        )
        # CRLF-only source keeps CRLF terminators.
        self.assertEqual(files["config/app.ini"],
                         "[core]\r\nport=8080\r\nmode=prod\r\n")
        # Old-side marker with complete new side adds the missing terminator.
        self.assertEqual(files["scripts/run.sh"],
                         "#!/bin/sh\nset -e\nexec app --serve\n")
        # Rename with hunks: old path gone, content modified at new path.
        self.assertNotIn("docs/old.md", files)
        self.assertEqual(files["docs/guide.md"], "# Guide\nbody\n")
        # Deleted path is gone; created file honors its no-newline marker.
        self.assertNotIn("tmp/cache.txt", files)
        self.assertEqual(files["src/version.py"], 'VERSION = "2.0"')
        self.assertEqual(list(files), sorted(files))
        self.assertEqual(
            [(h["path"], h["hunk"]) for h in rep["hunks"]],
            [
                ("src/server.py", 1), ("src/server.py", 2), ("src/server.py", 3),
                ("config/app.ini", 1),
                ("scripts/run.sh", 1),
                ("docs/guide.md", 1),
                ("tmp/cache.txt", 1),
                ("src/version.py", 1),
            ],
        )


class HunkLocationTest(unittest.TestCase):
    def test_offset_within_fuzz_radius(self):
        # The hunk header points at line 1; the real context is 2 lines away.
        files = {"f": "p\nq\nsame\nkeep\n"}
        patch = "--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n same\n-keep\n+KEPT\n"
        rep = apply(files, patch, max_fuzz=2)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["hunks"][0]["offset"], 2)
        self.assertEqual(rep["files"]["f"], "p\nq\nsame\nKEPT\n")

    def test_outside_fuzz_radius_fails(self):
        files = {"f": "p\nq\nsame\nkeep\n"}
        patch = "--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n same\n-keep\n+KEPT\n"
        rep = apply(files, patch, max_fuzz=1)
        self.assertFalse(rep["applied"])
        self.assertEqual(rep["error_code"], "HUNK_FAILED")
        self.assertEqual(rep["failed_at"], {"path": "f", "hunk": 1})

    def test_ambiguous_nearest_match(self):
        # Two exact matches at equal distance around base 1 -> AMBIGUOUS_HUNK.
        files = {"f": "old\nmid\nold\n"}
        patch = "--- a/f\n+++ b/f\n@@ -2 +2 @@\n-old\n+new\n"
        rep = apply(files, patch, max_fuzz=3)
        self.assertFalse(rep["applied"])
        self.assertEqual(rep["error_code"], "AMBIGUOUS_HUNK")
        self.assertEqual(rep["failed_at"], {"path": "f", "hunk": 1})

    def test_cumulative_delta_feeds_next_hunk_base(self):
        # First hunk inserts two lines; the second header still uses original
        # numbering, so its base must move by the accumulated delta (offset 0).
        files = {"f": "".join("l%d\n" % n for n in range(1, 7))}
        patch = (
            "--- a/f\n+++ b/f\n"
            "@@ -1,1 +1,3 @@\n l1\n+ins1\n+ins2\n"
            "@@ -4 +6 @@\n-l4\n+L4\n"
        )
        rep = apply(files, patch, max_fuzz=0)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual([h["offset"] for h in rep["hunks"]], [0, 0])
        self.assertEqual(rep["files"]["f"], "l1\nins1\nins2\nl2\nl3\nL4\nl5\nl6\n")

    def test_empty_old_side_inserts_at_a_when_b_is_zero(self):
        files = {"f": "a\nb\nc\n"}
        patch = "--- a/f\n+++ b/f\n@@ -2,0 +3,1 @@\n+INS\n"
        rep = apply(files, patch, max_fuzz=0)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "a\nb\nINS\nc\n")
        self.assertEqual(rep["hunks"][0]["offset"], 0)


class IncompleteLinesTest(unittest.TestCase):
    def test_split_doc_keeps_final_newline_state(self):
        self.assertEqual(split_doc("a\nb\n"),
                         {"lines": ["a", "b"], "crlf": False, "final_newline": True})
        self.assertEqual(split_doc("a\nb"),
                         {"lines": ["a", "b"], "crlf": False, "final_newline": False})
        self.assertEqual(split_doc(""),
                         {"lines": [], "crlf": False, "final_newline": True})

    def test_join_doc_roundtrip(self):
        for content in ("a\nb\n", "a\nb", "x\r\ny\r\n", "x\r\ny", ""):
            self.assertEqual(join_doc(split_doc(content)), content)

    def test_old_side_marker_but_complete_new_side_adds_newline(self):
        # Mirrors `diff -u old new_nl`: only the removed line carries the
        # incomplete-line marker, so the new file gains a terminator.
        files = {"f": "#!/bin/sh\nexec app"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,2 +1,3 @@\n #!/bin/sh\n"
            "-exec app\n" + NO_NEWLINE + "\n"
            "+set -e\n+exec app --serve\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "#!/bin/sh\nset -e\nexec app --serve\n")

    def test_markers_on_both_sides_keep_no_final_newline(self):
        # Mirrors `diff -u old new_nonl`: markers on both sides.
        files = {"f": "#!/bin/sh\nexec app"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,2 +1,3 @@\n #!/bin/sh\n"
            "-exec app\n" + NO_NEWLINE + "\n"
            "+set -e\n+exec app --serve\n" + NO_NEWLINE + "\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "#!/bin/sh\nset -e\nexec app --serve")

    def test_marker_after_context_line_covers_both_sides(self):
        files = {"f": "first\nlast"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n first\n"
            "-last\n" + NO_NEWLINE + "\n"
            "+LAST\n" + NO_NEWLINE + "\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "first\nLAST")

    def test_create_without_final_newline(self):
        patch = (
            "--- /dev/null\n+++ b/f\n@@ -0,0 +1 @@\n"
            "+VERSION = 1\n" + NO_NEWLINE + "\n"
        )
        rep = apply({"other": "x\n"}, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], 'VERSION = 1')

    def test_completed_final_line_restores_newline(self):
        files = {"f": "head\ntail"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n head\n"
            "-tail\n" + NO_NEWLINE + "\n+tail-extended\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "head\ntail-extended\n")

    def test_crlf_file_keeps_crlf_terminators(self):
        files = {"f": "[core]\r\nport=80\r\nmode=prod\r\n"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,3 +1,3 @@\n [core]\r\n"
            "-port=80\r\n+port=8080\r\n mode=prod\r\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "[core]\r\nport=8080\r\nmode=prod\r\n")

    def test_crlf_hunk_with_bare_lf_body_is_normalized(self):
        # A patch generated against the CRLF file but written with LF body
        # lines must still match and keep the file's CRLF terminators.
        files = {"f": "[core]\r\nport=80\r\nmode=prod\r\n"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,3 +1,3 @@\n [core]\n"
            "-port=80\n+port=8080\n mode=prod\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "[core]\r\nport=8080\r\nmode=prod\r\n")

    def test_mixed_line_endings_use_lf(self):
        files = {"f": "a\r\nb\n"}
        patch = "--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n a\r\n-b\n+B\n"
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "a\r\nB\n")


class ParseRobustnessTest(unittest.TestCase):
    def test_hunk_after_no_newline_marker_is_not_dropped(self):
        files = {"f": "a\nb\nc\n"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,1 +1,1 @@\n-a\n" + NO_NEWLINE + "\n+A\n"
            "@@ -2,2 +2,2 @@\n b\n-c\n+C\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual([h["hunk"] for h in rep["hunks"]], [1, 2])
        self.assertEqual(rep["files"]["f"], "A\nb\nC\n")

    def test_deletion_line_dashed_content_is_not_a_file_header(self):
        # Content "-- value" renders as deletion line "--- value"; it must be
        # distinguished from a real "--- a/path" file header.
        files = {"f": "head\n-- value\ntail\n"}
        patch = (
            "--- a/f\n+++ b/f\n@@ -1,3 +1,3 @@\n head\n"
            "--- value\n+-- VALUE\n tail\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "head\n-- VALUE\ntail\n")

    def test_count_mismatch_is_malformed(self):
        patch = "--- a/f\n+++ b/f\n@@ -1,3 +1,3 @@\n-old\n+new\n"
        rep = apply({"f": "old\n"}, patch)
        self.assertFalse(rep["applied"])
        self.assertEqual(rep["error_code"], "MALFORMED_PATCH")
        self.assertIsNone(rep["failed_at"])

    def test_bad_body_prefix_is_malformed(self):
        patch = "--- a/f\n+++ b/f\n@@ -1 +1 @@\n~old\n+new\n"
        rep = apply({"f": "old\n"}, patch)
        self.assertEqual(rep["error_code"], "MALFORMED_PATCH")

    def test_orphan_marker_is_malformed(self):
        patch = "--- a/f\n+++ b/f\n@@ -1 +1 @@\n" + NO_NEWLINE + "\n-old\n+new\n"
        rep = apply({"f": "old\n"}, patch)
        self.assertEqual(rep["error_code"], "MALFORMED_PATCH")

    def test_no_sections_is_malformed(self):
        rep = apply({"f": "x\n"}, "Subject: nothing here\n")
        self.assertEqual(rep["error_code"], "MALFORMED_PATCH")

    def test_default_count_is_one(self):
        patch = "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-old\n+new\n"
        rep = apply({"f": "old\n"}, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"]["f"], "new\n")


class RenameAndFileOpsTest(unittest.TestCase):
    def test_pure_rename_without_hunks(self):
        files = {"old": "body\n"}
        patch = "diff --git a/old b/new\nrename from old\nrename to new\n"
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertEqual(rep["files"], {"new": "body\n"})
        self.assertEqual(rep["hunks"], [])

    def test_rename_with_content_hunks(self):
        files = {"docs/old.md": "# Old\nbody\n"}
        patch = (
            "diff --git a/docs/old.md b/docs/guide.md\n"
            "rename from docs/old.md\nrename to docs/guide.md\n"
            "--- a/docs/old.md\n+++ b/docs/guide.md\n"
            "@@ -1,2 +1,2 @@\n-# Old\n+# Guide\n body\n"
        )
        rep = apply(files, patch)
        self.assertTrue(rep["applied"], rep["error_code"])
        self.assertNotIn("docs/old.md", rep["files"])
        self.assertEqual(rep["files"]["docs/guide.md"], "# Guide\nbody\n")
        self.assertEqual(rep["hunks"][0]["path"], "docs/guide.md")

    def test_rename_header_mismatch_is_malformed(self):
        patch = (
            "diff --git a/x b/y\nrename from x\nrename to z\n"
            "--- a/x\n+++ b/y\n@@ -1 +1 @@\n-a\n+b\n"
        )
        rep = apply({"x": "a\n"}, patch)
        self.assertEqual(rep["error_code"], "MALFORMED_PATCH")

    def test_create_into_existing_path(self):
        patch = "--- /dev/null\n+++ b/f\n@@ -0,0 +1 @@\n+x\n"
        rep = apply({"f": "old\n"}, patch)
        self.assertFalse(rep["applied"])
        self.assertEqual(rep["error_code"], "FILE_EXISTS")
        self.assertEqual(rep["failed_at"], {"path": "f", "hunk": None})

    def test_modify_missing_file(self):
        patch = "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n"
        rep = apply({"g": "a\n"}, patch)
        self.assertEqual(rep["error_code"], "FILE_NOT_FOUND")
        self.assertEqual(rep["failed_at"], {"path": "f", "hunk": None})

    def test_repeated_path_is_path_conflict(self):
        patch = (
            "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n"
            "--- a/f\n+++ b/f\n@@ -2 +2 @@\n-c\n+d\n"
        )
        rep = apply({"f": "a\nc\n"}, patch)
        self.assertEqual(rep["error_code"], "PATH_CONFLICT")
        self.assertEqual(rep["failed_at"], {"path": "f", "hunk": None})

    def test_delete_must_empty_the_file(self):
        # Only one of the two old lines is removed; residual content fails.
        patch = "--- a/f\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n"
        rep = apply({"f": "a\nb\n"}, patch)
        self.assertEqual(rep["error_code"], "HUNK_FAILED")
        self.assertEqual(rep["failed_at"], {"path": "f", "hunk": 1})


class TransactionAndSchemaTest(unittest.TestCase):
    def test_failure_rolls_back_every_change(self):
        files = {"a": "x\n", "b": "p\nq\n"}
        original = dict(files)
        # First section applies, second section cannot find its context.
        bad_patch = (
            "--- a/a\n+++ b/a\n@@ -1 +1 @@\n-x\n+X\n"
            "--- a/b\n+++ b/b\n@@ -1,2 +1,2 @@\n nope\n-q\n+Q\n"
        )
        rep = apply(files, bad_patch, max_fuzz=0)
        self.assertEqual(rep["error_code"], "HUNK_FAILED")
        self.assertEqual(rep["files"], original)
        self.assertEqual(rep["hunks"], [])
        # And the input mapping itself must remain untouched.
        self.assertEqual(files, original)
        good_patch = (
            "--- a/a\n+++ b/a\n@@ -1 +1 @@\n-x\n+X\n"
            "--- a/b\n+++ b/b\n@@ -1,2 +1,2 @@\n p\n-q\n+Q\n"
        )
        self.assertTrue(apply(original, good_patch)["applied"])

    def test_files_sorted_by_path_on_success_and_failure(self):
        files = {"z/b": "x\n", "z/a": "x\n", "a": "x\n"}
        patch = "--- /dev/null\n+++ b/z/c\n@@ -0,0 +1 @@\n+x\n"
        rep = apply(files, patch)
        self.assertTrue(rep["applied"])
        self.assertEqual(list(rep["files"]), ["a", "z/a", "z/b", "z/c"])
        bad = apply(files, "--- a/missing\n+++ b/missing\n@@ -1 +1 @@\n-x\n+y\n")
        self.assertEqual(list(bad["files"]), ["a", "z/a", "z/b"])

    def test_invalid_schema_raises_patch_apply_error(self):
        from patchapply import PatchApplyError
        with self.assertRaises(PatchApplyError):
            evaluate_case({"name": "", "files": {"f": "x"}, "patch": ""})
        with self.assertRaises(PatchApplyError):
            evaluate_case({"name": "n", "files": {}, "patch": ""})
        with self.assertRaises(PatchApplyError):
            evaluate_case({"name": "n", "files": {"f": "x"}, "patch": "",
                           "options": {"max_fuzz": -1}})
        with self.assertRaises(PatchApplyError):
            evaluate_case({"name": "n", "files": {"f": "x"}, "patch": "",
                           "options": {"max_fuzz": True}})

    def test_mid_file_hunk_failure_rolls_back_earlier_hunk(self):
        files = {"f": "a\nb\nc\nd\n"}
        patch = (
            "--- a/f\n+++ b/f\n"
            "@@ -1,1 +1,1 @@\n-a\n+A\n"
            "@@ -4 +4 @@\n-ZZZ\n+D\n"
        )
        rep = apply(files, patch, max_fuzz=0)
        self.assertFalse(rep["applied"])
        self.assertEqual(rep["error_code"], "HUNK_FAILED")
        self.assertEqual(rep["failed_at"], {"path": "f", "hunk": 2})
        self.assertEqual(rep["files"]["f"], "a\nb\nc\nd\n")
        self.assertEqual(files["f"], "a\nb\nc\nd\n")
        self.assertEqual(rep["hunks"], [])

    def test_malformed_report_contract(self):
        rep = apply({"f": "x\n"}, "garbage")
        self.assertTrue(rep["valid"])
        self.assertFalse(rep["applied"])
        self.assertEqual(rep["error_code"], "MALFORMED_PATCH")
        self.assertIsNone(rep["failed_at"])
        self.assertEqual(rep["hunks"], [])


if __name__ == "__main__":
    unittest.main()
