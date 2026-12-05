import json
import unittest
from pathlib import Path

from vfsguard import evaluate_case
from vfsguard.overlay import MAX_SYMLINKS, Overlay, Reject, load_lower

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def expect(code):
    def deco(fn):
        def wrapped(self):
            with self.assertRaises(Reject) as ctx:
                fn(self)
            self.assertEqual(ctx.exception.code, code)
        return wrapped
    return deco


class BasicOverlayTest(unittest.TestCase):
    def test_layers_and_listing(self):
        res = load("basic_vfsguard.json")["results"]
        self.assertEqual([res[0]["layer"], res[2]["layer"]], ["lower", "upper"])
        self.assertEqual([e["name"] for e in res[4]["entries"]], ["main.py", "new.py"])
        self.assertEqual(res[8]["content"], "n = 2")
        self.assertEqual(res[16]["error_code"], "EXISTS")

    def test_commit_and_rollback(self):
        res = load("basic_vfsguard.json")["results"]
        self.assertEqual([(c["path"], c["change"]) for c in res[10]["changes"]], [
            ("/build", "added"), ("/build/out", "added"), ("/etc/app.conf", "modified"),
            ("/src/new.py", "added"), ("/src/util.py", "deleted")])
        self.assertEqual(res[12]["changes"], [{"path": "/docs/a.md", "change": "added", "type": "file"}])
        self.assertEqual(res[13]["entries"], [])


class OverlaySemanticsTest(unittest.TestCase):
    def setUp(self):
        self.fs = Overlay(load_lower([
            {"path": "/etc/app.conf", "type": "file", "content": "v=1"},
            {"path": "/src/main.py", "type": "file", "content": "print(1)"},
            {"path": "/src/util.py", "type": "file", "content": "x = 1"},
            {"path": "/docs", "type": "dir"},
            {"path": "/link", "type": "symlink", "target": "src/main.py"},
        ]))

    def test_copy_up_then_delete_leaves_whiteout(self):
        self.fs.op_write("/src/util.py", "rewritten")
        self.fs.op_delete("/src/util.py", False)
        self.assertIn("/src/util.py", self.fs.whiteouts)
        self.assertNotIn("/src/util.py", self.fs.upper)
        self.assertIsNone(self.fs.lookup(["src", "util.py"]))
        with self.assertRaises(Reject) as ctx:
            self.fs.op_read("/src/util.py")
        self.assertEqual(ctx.exception.code, "NOT_FOUND")

    def test_recreate_file_clears_whiteout(self):
        self.fs.op_delete("/src/util.py", False)
        self.assertIn("/src/util.py", self.fs.whiteouts)
        self.fs.op_write("/src/util.py", "fresh")
        self.assertNotIn("/src/util.py", self.fs.whiteouts)
        self.assertEqual(self.fs.op_read("/src/util.py")["content"], "fresh")

    def test_recreate_dir_is_opaque_and_hides_lower(self):
        lower = load_lower([
            {"path": "/cache", "type": "dir"},
            {"path": "/cache/x.bin", "type": "file", "content": "1"},
            {"path": "/cache/sub/y.bin", "type": "file", "content": "2"},
        ])
        fs = Overlay(lower)
        fs.op_delete("/cache", True)
        fs.op_mkdir("/cache")
        self.assertIn("/cache", fs.opaques)
        self.assertEqual(fs.op_list("/cache")["entries"], [])
        self.assertIsNone(fs.lookup(["cache", "x.bin"]))
        # A new child of the opaque dir is visible; lower children stay hidden.
        fs.op_write("/cache/new.bin", "n")
        self.assertEqual([e["name"] for e in fs.op_list("/cache")["entries"]], ["new.bin"])

    def test_upper_non_directory_masks_lower_subtree(self):
        lower = load_lower([
            {"path": "/d", "type": "dir"},
            {"path": "/d/child", "type": "file", "content": "c"},
        ])
        fs = Overlay(lower)
        fs.op_delete("/d", True)
        fs.op_symlink("/d", "elsewhere")
        self.assertIsNone(fs.lookup(["d", "child"]))
        self.assertEqual(fs.op_stat("/d", False)["type"], "symlink")

    def test_relative_symlink_resolves_against_link_directory(self):
        self.fs.op_mkdir("/build")
        self.fs.op_symlink("/build/out", "../src/new.py")
        self.fs.op_write("/src/new.py", "n = 2")
        comps, node = self.fs.resolve("/build/out", True)
        self.assertEqual(comps, ["src", "new.py"])
        self.assertEqual(self.fs.op_read("/build/out")["content"], "n = 2")

    def test_dotdot_acts_on_physical_directory(self):
        fs = Overlay(load_lower([{"path": "/a/b/f", "type": "file"}]))
        comps, _ = fs.resolve("/a/../a/b/f", True)
        self.assertEqual(comps, ["a", "b", "f"])

    def test_path_escape_on_root_crossing_dotdot(self):
        with self.assertRaises(Reject) as ctx:
            self.fs.resolve("/../etc", True)
        self.assertEqual(ctx.exception.code, "PATH_ESCAPE")
        self.fs.op_mkdir("/proj")
        # Two levels deep, so three ".." components cross the sandbox root.
        self.fs.op_mkdir("/proj/deep")
        self.fs.op_symlink("/proj/deep/up", "../../../etc")
        with self.assertRaises(Reject) as ctx2:
            self.fs.resolve("/proj/deep/up/passwd", True)
        self.assertEqual(ctx2.exception.code, "PATH_ESCAPE")
        # A link whose ".." reaches (but does not cross) the root resolves
        # normally; a missing target name then yields NOT_FOUND.
        self.fs.op_symlink("/proj/rootlink", "../etc")
        with self.assertRaises(Reject) as ctx3:
            self.fs.op_read("/proj/rootlink/passwd")
        self.assertEqual(ctx3.exception.code, "NOT_FOUND")

    def test_symlink_loop_limit(self):
        lower = [{"path": "/l0", "type": "symlink", "target": "l1"}]
        for i in range(1, MAX_SYMLINKS + 2):
            lower.append({"path": f"/l{i}", "type": "symlink", "target": f"l{i + 1}"})
        fs = Overlay(load_lower(lower))
        with self.assertRaises(Reject) as ctx:
            fs.resolve("/l0", True)
        self.assertEqual(ctx.exception.code, "SYMLINK_LOOP")

    def test_self_referential_symlink_is_a_loop(self):
        fs = Overlay(load_lower([{"path": "/s", "type": "symlink", "target": "s"}]))
        with self.assertRaises(Reject) as ctx:
            fs.resolve("/s", True)
        self.assertEqual(ctx.exception.code, "SYMLINK_LOOP")

    def test_stat_no_follow_keeps_symlink(self):
        out = self.fs.op_stat("/link", False)
        self.assertEqual(out, {"resolved": "/link", "type": "symlink"})

    def test_error_codes(self):
        cases = [
            ("NOT_FOUND", lambda: self.fs.op_read("/missing")),
            ("IS_DIR", lambda: self.fs.op_read("/src")),
            ("IS_DIR", lambda: self.fs.op_write("/src", "x")),
            ("NOT_DIR", lambda: self.fs.op_list("/src/main.py")),
            ("EXISTS", lambda: self.fs.op_mkdir("/src")),
            ("BUSY", lambda: self.fs.op_delete("/", False)),
            ("NOT_EMPTY", lambda: self.fs.op_delete("/src", False)),
            ("NOT_FOUND", lambda: self.fs.op_mkdir("/no/such/parent")),
        ]
        for code, fn in cases:
            with self.assertRaises(Reject) as ctx:
                fn()
            self.assertEqual(ctx.exception.code, code)

    def test_dangling_symlink_write_creates_at_target(self):
        fs = Overlay(load_lower([{"path": "/d", "type": "symlink", "target": "new.txt"}]))
        fs.op_write("/d", "hello")
        self.assertEqual(fs.op_read("/new.txt")["content"], "hello")
        self.assertNotIn("/d", fs.upper)

    def test_failed_operation_is_atomic(self):
        before = (dict(self.fs.upper), set(self.fs.whiteouts), set(self.fs.opaques))
        with self.assertRaises(Reject):
            self.fs.op_write("/src", "x")
        self.assertEqual(
            (self.fs.upper, self.fs.whiteouts, self.fs.opaques), before)

    def test_change_types_include_replaced(self):
        fs = Overlay(load_lower([{"path": "/f", "type": "file", "content": "1"}]))
        fs.op_delete("/f", False)
        fs.op_symlink("/f", "target")
        change = [c for c in fs._changes() if c["path"] == "/f"][0]
        self.assertEqual(change, {"path": "/f", "change": "replaced", "type": "symlink"})

    def test_changes_sorted_by_component_sequence(self):
        fs = Overlay(load_lower([]))
        fs.op_mkdir("/a")
        fs.op_mkdir("/a/b")
        fs.op_mkdir("/a-b")
        for p in ("/a/b/x", "/a/az", "/a-b/x", "/z"):
            fs.op_write(p, "c")
        order = [c["path"] for c in fs._changes()]
        # Component-wise ordering: within "/a", names compare by code point
        # ("az" < "b"), and the sibling "/a-b" follows every "/a/..." path;
        # raw string ordering would instead pull "/a-b/..." ahead of "/a/...".
        self.assertEqual(order, ["/a", "/a/az", "/a/b", "/a/b/x",
                                 "/a-b", "/a-b/x", "/z"])
        self.assertNotEqual(order, sorted(order))

    def test_rollback_restores_whiteout_and_opaque_and_baseline(self):
        lower = load_lower([
            {"path": "/d", "type": "dir"},
            {"path": "/d/a", "type": "file", "content": "1"},
        ])
        fs = Overlay(lower)
        fs.op_delete("/d", True)
        fs.op_mkdir("/d")
        fs.op_commit()
        fs.op_write("/y", "z")
        rolled = fs.op_rollback()
        self.assertEqual([c["path"] for c in rolled["changes"]], ["/y"])
        self.assertIn("/d", fs.opaques)
        self.assertIsNone(fs.lookup(["y"]))
        self.assertEqual(fs._changes(), [])

    def test_replay_is_deterministic(self):
        payload = json.loads((FIXTURES / "strict_vfsguard.json").read_text(encoding="utf-8"))
        first = json.dumps(evaluate_case(payload), sort_keys=True, ensure_ascii=False)
        for _ in range(3):
            again = json.dumps(evaluate_case(payload), sort_keys=True, ensure_ascii=False)
            self.assertEqual(again, first)


class StrictFixtureTest(unittest.TestCase):
    def test_strict_results(self):
        res = load("strict_vfsguard.json")["results"]
        # copy-up then delete still hides the lower file.
        self.assertEqual(res[2]["error_code"], "NOT_FOUND")
        # recreated directory is opaque: lower children invisible.
        self.assertEqual(res[5]["entries"], [])
        # "../../etc" from the resolved directory /proj crosses the sandbox
        # root via "..", and writing a lower directory is rejected.
        self.assertEqual(res[7]["error_code"], "PATH_ESCAPE")
        self.assertEqual(res[8]["error_code"], "IS_DIR")
        self.assertEqual([(c["path"], c["change"]) for c in res[10]["changes"]], [
            ("/cache/sub", "deleted"),
            ("/cache/sub/y.bin", "deleted"),
            ("/cache/x.bin", "deleted"),
            ("/proj/a.txt", "deleted"),
            ("/proj/up", "added"),
            ("/proj-x/w", "added"),
        ])

