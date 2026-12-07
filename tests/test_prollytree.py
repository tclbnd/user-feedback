import unittest

from prollytree import Store, build, diff, items


class SnapshotTests(unittest.TestCase):
    def test_small_snapshot_is_readable(self):
        store = Store()
        root = build(store, [("delta", 1), ("delta", {"value": 2})])
        self.assertEqual(list(items(store, root)), [("delta", {"value": 2})])
        self.assertEqual((root.size, root.level), (1, 0))

    def test_scalar_update(self):
        store = Store()
        left = build(store, [("s", "old")])
        right = build(store, [("s", "new")])
        old, new = {"found": True, "value": "old"}, {"found": True, "value": "new"}
        self.assertEqual(diff(store, left, store, right)["changes"], [["s", old, new]])
