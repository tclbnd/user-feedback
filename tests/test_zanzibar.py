import unittest
from zanzibar import run_scenario


class BasicZanzibarTests(unittest.TestCase):
    def test_direct_and_computed_userset(self):
        ns = {
            "doc": {
                "owner": {"op": "this"},
                "viewer": {"op": "union", "children": [{"op": "this"}, {"op": "computed_userset", "relation": "owner"}]},
            }
        }
        tups = [{"object": "doc:1", "relation": "owner", "subject": "user:alice"}]
        res = run_scenario(ns, tups, 16, [{"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:alice"}])
        self.assertTrue(res[0]["allowed"])

    def test_write_and_delete_idempotent(self):
        ns = {"doc": {"viewer": {"op": "this"}}}
        t = {"object": "doc:1", "relation": "viewer", "subject": "user:a"}
        res = run_scenario(ns, [], 16, [{"op": "write", "tuple": t}, {"op": "write", "tuple": t}, {"op": "delete", "tuple": t}, {"op": "delete", "tuple": t}])
        self.assertEqual([r.get("added", r.get("removed")) for r in res], [True, False, True, False])


if __name__ == "__main__":
    unittest.main()
