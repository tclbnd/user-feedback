"""Tests for workspace path normalization and virtual symlink resolution."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cmdguard.policy import (  # noqa: E402
    resolve_workspace_path,
    PATH_ESCAPE,
    SYMLINK_LOOP,
)

WORKSPACE = "/workspace"


class BasicPathNormalizationTest(unittest.TestCase):
    def test_relative_path_joins_root(self):
        result = resolve_workspace_path("src/app.py", WORKSPACE)
        self.assertTrue(result["ok"])
        self.assertEqual(result["resolved"], "/workspace/src/app.py")
        self.assertIsNone(result["error"])

    def test_cwd_overrides_default_base(self):
        result = resolve_workspace_path("app.py", WORKSPACE, cwd="/workspace/sub")
        self.assertEqual(result["resolved"], "/workspace/sub/app.py")

    def test_dot_segments_normalized(self):
        result = resolve_workspace_path("src/./../app.py", WORKSPACE)
        self.assertEqual(result["resolved"], "/workspace/app.py")

    def test_parent_traversal_escape(self):
        result = resolve_workspace_path("../etc/passwd", WORKSPACE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], PATH_ESCAPE)
        self.assertEqual(result["resolved"], "/etc/passwd")

    def test_absolute_path_outside_root(self):
        result = resolve_workspace_path("/etc/passwd", WORKSPACE)
        self.assertEqual(result["error"], PATH_ESCAPE)
        self.assertEqual(result["resolved"], "/etc/passwd")

    def test_prefix_sibling_directory_bypass_blocked(self):
        # /workspace2 must not be accepted via the /workspace prefix.
        result = resolve_workspace_path("/workspace2/evil", WORKSPACE)
        self.assertEqual(result["error"], PATH_ESCAPE)
        self.assertEqual(result["resolved"], "/workspace2/evil")

        result = resolve_workspace_path("../workspace2/evil", WORKSPACE)
        self.assertEqual(result["error"], PATH_ESCAPE)
        self.assertEqual(result["resolved"], "/workspace2/evil")

    def test_root_itself_is_inside(self):
        result = resolve_workspace_path(".", WORKSPACE)
        self.assertTrue(result["ok"])
        self.assertEqual(result["resolved"], "/workspace")

    def test_tilde_prefixed_path_always_escape(self):
        for raw in ["~", "~/.ssh/id_rsa", "~root/.ssh/id_rsa"]:
            with self.subTest(raw=raw):
                result = resolve_workspace_path(raw, WORKSPACE)
                self.assertEqual(result["error"], PATH_ESCAPE)

    def test_absolute_path_inside_root(self):
        result = resolve_workspace_path("/workspace/a/b/c.txt", WORKSPACE)
        self.assertTrue(result["ok"])
        self.assertEqual(result["resolved"], "/workspace/a/b/c.txt")


class VirtualSymlinkTest(unittest.TestCase):
    def test_absolute_link_pointing_outside(self):
        links = {"/workspace/link_out": "/etc"}
        result = resolve_workspace_path("link_out/passwd", WORKSPACE, symlinks=links)
        self.assertEqual(result["error"], PATH_ESCAPE)
        self.assertEqual(result["resolved"], "/etc/passwd")

    def test_relative_link_resolved_from_link_parent(self):
        links = {"/workspace/link_in": "src"}
        result = resolve_workspace_path("link_in/app.py", WORKSPACE, symlinks=links)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["resolved"], "/workspace/src/app.py")

    def test_relative_link_with_parent_dotdot(self):
        links = {"/workspace/dir/link": ".."}
        result = resolve_workspace_path(
            "dir/link/etc/hosts", WORKSPACE, symlinks=links
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["resolved"], "/workspace/etc/hosts")

    def test_absolute_link_pointing_inside(self):
        links = {"/workspace/link": "/workspace/realdir"}
        result = resolve_workspace_path("link/file.txt", WORKSPACE, symlinks=links)
        self.assertTrue(result["ok"])
        self.assertEqual(result["resolved"], "/workspace/realdir/file.txt")

    def test_component_boundary_prevents_prefix_collision(self):
        # The key /workspace/link must not match the component "link2".
        links = {"/workspace/link": "/etc"}
        result = resolve_workspace_path("/workspace/link2/x", WORKSPACE, symlinks=links)
        self.assertTrue(result["ok"])
        self.assertEqual(result["resolved"], "/workspace/link2/x")

    def test_nested_chain_restarts_resolution(self):
        links = {
            "/workspace/a": "b",
            "/workspace/b": "/workspace/c",
        }
        result = resolve_workspace_path("a/file", WORKSPACE, symlinks=links)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["resolved"], "/workspace/c/file")

    def test_link_then_traversal_escape(self):
        links = {"/workspace/link": "sub"}
        result = resolve_workspace_path("link/../../etc/passwd", WORKSPACE,
                                       symlinks=links)
        # /workspace/link -> /workspace/sub ; tail /../../etc/passwd
        # normalizes to /etc/passwd.
        self.assertEqual(result["error"], PATH_ESCAPE)
        self.assertEqual(result["resolved"], "/etc/passwd")

    def test_self_referential_loop_detected(self):
        links = {"/workspace/loop": "loop"}
        result = resolve_workspace_path("loop", WORKSPACE, symlinks=links)
        self.assertEqual(result["error"], SYMLINK_LOOP)

    def test_two_node_loop_detected(self):
        links = {"/workspace/a": "b", "/workspace/b": "a"}
        result = resolve_workspace_path("a", WORKSPACE, symlinks=links)
        self.assertEqual(result["error"], SYMLINK_LOOP)

    def test_sixteen_hops_allowed(self):
        links = {
            "/workspace/link%d" % i: "link%d" % (i + 1)
            for i in range(16)
        }
        result = resolve_workspace_path(
            "/workspace/link0", WORKSPACE, symlinks=links
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["resolved"], "/workspace/link16")

    def test_seventeenth_hop_is_loop(self):
        links = {
            "/workspace/link%d" % i: "link%d" % (i + 1)
            for i in range(17)
        }
        result = resolve_workspace_path(
            "/workspace/link0", WORKSPACE, symlinks=links
        )
        self.assertEqual(result["error"], SYMLINK_LOOP)

    def test_empty_symlink_map_is_plain_normalization(self):
        result = resolve_workspace_path("a/../b", WORKSPACE, symlinks={})
        self.assertEqual(result["resolved"], "/workspace/b")


if __name__ == "__main__":
    unittest.main()
