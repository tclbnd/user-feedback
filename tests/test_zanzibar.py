import unittest
from zanzibar import run_scenario
from zanzibar.engine import (
    ZanzibarEngine,
    CYCLE_DETECTED,
    MAX_DEPTH_EXCEEDED,
    UNKNOWN_NAMESPACE,
    UNKNOWN_RELATION,
)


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


class WildcardSubjectTests(unittest.TestCase):
    def test_same_type_wildcard_allows_matching_type(self):
        ns = {"doc": {"viewer": {"op": "this"}}}
        tups = [{"object": "doc:1", "relation": "viewer", "subject": "user:*"}]
        res = run_scenario(
            ns,
            tups,
            16,
            [
                {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:alice"},
                {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:bob"},
            ],
        )
        self.assertTrue(res[0]["allowed"])
        self.assertTrue(res[1]["allowed"])

    def test_wildcard_is_type_isolated(self):
        ns = {"doc": {"viewer": {"op": "this"}}}
        tups = [{"object": "doc:1", "relation": "viewer", "subject": "user:*"}]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "bot:ci"},
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "group:staff"},
        ])
        self.assertFalse(res[0]["allowed"])
        self.assertFalse(res[1]["allowed"])

    def test_explicit_subject_still_matches_with_wildcard_present(self):
        ns = {"doc": {"viewer": {"op": "union", "children": [{"op": "this"}]}}}
        tups = [
            {"object": "doc:1", "relation": "viewer", "subject": "user:*"},
            {"object": "doc:1", "relation": "viewer", "subject": "user:alice"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:alice"},
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:bob"},
        ])
        self.assertTrue(res[0]["allowed"])
        self.assertTrue(res[1]["allowed"])


class TupleToUsersetTests(unittest.TestCase):
    def test_parent_chain_inheritance(self):
        ns = {
            "folder": {
                "parent": {"op": "this"},
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "this"},
                        {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
                    ],
                },
            },
            "doc": {
                "parent": {"op": "this"},
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "this"},
                        {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
                    ],
                },
            },
        }
        tups = [
            {"object": "folder:root", "relation": "viewer", "subject": "user:carol"},
            {"object": "folder:sub", "relation": "parent", "subject": "folder:root"},
            {"object": "doc:1", "relation": "parent", "subject": "folder:sub"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:carol"},
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:dave"},
        ])
        self.assertTrue(res[0]["allowed"])
        self.assertFalse(res[1]["allowed"])

    def test_undefined_target_type_and_relation_are_skipped(self):
        ns = {
            "folder": {"viewer": {"op": "this"}},
            "doc": {
                "parent": {"op": "this"},
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "this"},
                        {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
                    ],
                },
            },
        }
        tups = [
            # target type "ghost" undefined -> skipped
            {"object": "doc:1", "relation": "parent", "subject": "ghost:x"},
            # target defines "doc" but not relation "viewer" -> skipped
            {"object": "doc:1", "relation": "parent", "subject": "doc:2"},
            # valid folder parent -> allowed
            {"object": "doc:1", "relation": "parent", "subject": "folder:f"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:z"},
        ])
        self.assertFalse(res[0]["allowed"])

    def test_userset_and_wildcard_targets_not_followed(self):
        ns = {
            "folder": {"viewer": {"op": "this"}},
            "doc": {
                "parent": {"op": "this"},
                "viewer": {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
            },
        }
        tups = [
            {"object": "doc:1", "relation": "parent", "subject": "folder:f#viewer"},
            {"object": "doc:1", "relation": "parent", "subject": "folder:*"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:z"},
        ])
        self.assertFalse(res[0]["allowed"])


class SetOperatorTests(unittest.TestCase):
    def _ns(self):
        return {
            "group": {"member": {"op": "this"}},
            "doc": {
                "rel_a": {"op": "this"},
                "rel_b": {"op": "this"},
                "publish": {
                    "op": "intersection",
                    "children": [
                        {"op": "computed_userset", "relation": "rel_a"},
                        {"op": "computed_userset", "relation": "rel_b"},
                    ],
                },
                "viewer": {"op": "this"},
                "banned": {"op": "this"},
                "safe_viewer": {
                    "op": "exclusion",
                    "base": {"op": "computed_userset", "relation": "viewer"},
                    "subtract": {"op": "computed_userset", "relation": "banned"},
                },
            },
        }

    def test_intersection_diamond_shared_group_not_pruned(self):
        # Both intersection branches reach the *same* group membership. A
        # global `visited` set would leave `group:a#member` marked after the
        # first (true) branch and wrongly return false on the second.
        ns = self._ns()
        tups = [
            {"object": "doc:1", "relation": "rel_a", "subject": "group:a#member"},
            {"object": "doc:1", "relation": "rel_b", "subject": "group:a#member"},
            {"object": "group:a", "relation": "member", "subject": "user:alice"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "publish", "subject": "user:alice"},
        ])
        self.assertTrue(res[0]["allowed"])
        self.assertEqual(res[0]["diagnostics"], [])

    def test_intersection_requires_every_branch(self):
        ns = self._ns()
        tups = [
            {"object": "doc:1", "relation": "rel_a", "subject": "user:alice"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "publish", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])

    def test_empty_intersection_is_false(self):
        ns = {"doc": {"publish": {"op": "intersection", "children": []}}}
        res = run_scenario(ns, [], 16, [
            {"op": "check", "object": "doc:1", "relation": "publish", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])

    def test_exclusion_subtracts_blacklist(self):
        ns = self._ns()
        tups = [
            {"object": "doc:1", "relation": "viewer", "subject": "user:alice"},
            {"object": "doc:1", "relation": "banned", "subject": "user:alice"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "safe_viewer", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])

    def test_exclusion_allows_when_not_banned(self):
        ns = self._ns()
        tups = [
            {"object": "doc:1", "relation": "viewer", "subject": "user:alice"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "safe_viewer", "subject": "user:alice"},
        ])
        self.assertTrue(res[0]["allowed"])

    def test_exclusion_base_false_short_circuits(self):
        ns = {
            "doc": {
                "banned": {"op": "this"},
                "safe": {
                    "op": "exclusion",
                    "base": {"op": "this"},
                    "subtract": {"op": "computed_userset", "relation": "banned"},
                },
            }
        }
        tups = [{"object": "doc:1", "relation": "banned", "subject": "user:alice"}]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "doc:1", "relation": "safe", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])


class DiagnosticsTests(unittest.TestCase):
    def _cycle_ns(self):
        return {"group": {"member": {"op": "this"}}}

    def test_cycle_detected_on_current_path(self):
        ns = self._cycle_ns()
        tups = [
            {"object": "group:a", "relation": "member", "subject": "group:b#member"},
            {"object": "group:b", "relation": "member", "subject": "group:a#member"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "group:a", "relation": "member", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])
        self.assertEqual(res[0]["diagnostics"], [CYCLE_DETECTED])

    def test_diamond_dag_is_not_a_cycle(self):
        # A shared group reachable by two independent paths must stay valid.
        ns = self._cycle_ns()
        tups = [
            {"object": "group:shared", "relation": "member", "subject": "user:alice"},
            {"object": "group:a", "relation": "member", "subject": "group:shared#member"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "group:a", "relation": "member", "subject": "user:alice"},
        ])
        self.assertTrue(res[0]["allowed"])
        self.assertEqual(res[0]["diagnostics"], [])

    def test_max_depth_exceeded(self):
        ns = {
            "folder": {
                "parent": {"op": "this"},
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "this"},
                        {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
                    ],
                },
            }
        }
        tups = [
            {"object": "folder:1", "relation": "parent", "subject": "folder:2"},
            {"object": "folder:2", "relation": "parent", "subject": "folder:3"},
            {"object": "folder:3", "relation": "parent", "subject": "folder:4"},
        ]
        res = run_scenario(ns, tups, 2, [
            {"op": "check", "object": "folder:1", "relation": "viewer", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])
        self.assertEqual(res[0]["diagnostics"], [MAX_DEPTH_EXCEEDED])

    def test_depth_within_limit_is_allowed(self):
        ns = {
            "folder": {
                "parent": {"op": "this"},
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "this"},
                        {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
                    ],
                },
            }
        }
        tups = [
            {"object": "folder:2", "relation": "parent", "subject": "folder:3"},
            {"object": "folder:3", "relation": "viewer", "subject": "user:alice"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "check", "object": "folder:2", "relation": "viewer", "subject": "user:alice"},
        ])
        self.assertTrue(res[0]["allowed"])
        self.assertEqual(res[0]["diagnostics"], [])

    def test_unknown_namespace(self):
        ns = {"doc": {"viewer": {"op": "this"}}}
        res = run_scenario(ns, [], 16, [
            {"op": "check", "object": "ghost:1", "relation": "viewer", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])
        self.assertEqual(res[0]["diagnostics"], [UNKNOWN_NAMESPACE])

    def test_unknown_relation(self):
        ns = {"doc": {"viewer": {"op": "this"}}}
        res = run_scenario(ns, [], 16, [
            {"op": "check", "object": "doc:1", "relation": "editor", "subject": "user:alice"},
        ])
        self.assertFalse(res[0]["allowed"])
        self.assertEqual(res[0]["diagnostics"], [UNKNOWN_RELATION])

    def test_diagnostics_deduplicated_and_sorted(self):
        ns = {
            "doc": {
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "computed_userset", "relation": "missing"},
                        {"op": "computed_userset", "relation": "missing"},
                    ],
                }
            }
        }
        res = run_scenario(ns, [], 16, [
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:alice"},
        ])
        # union evaluates all (no true short-circuit) and dedupes diagnostics.
        self.assertEqual(res[0]["diagnostics"], [UNKNOWN_RELATION])

    def test_diagnostics_reset_between_checks(self):
        ns = {"doc": {"viewer": {"op": "this"}}}
        res = run_scenario(ns, [], 16, [
            {"op": "check", "object": "ghost:1", "relation": "viewer", "subject": "user:alice"},
            {"op": "check", "object": "doc:1", "relation": "viewer", "subject": "user:alice"},
        ])
        self.assertEqual(res[0]["diagnostics"], [UNKNOWN_NAMESPACE])
        self.assertEqual(res[1]["diagnostics"], [])


class ListObjectsTests(unittest.TestCase):
    def _ns(self):
        return {
            "folder": {
                "parent": {"op": "this"},
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "this"},
                        {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
                    ],
                },
            },
            "doc": {
                "parent": {"op": "this"},
                "viewer": {
                    "op": "union",
                    "children": [
                        {"op": "this"},
                        {"op": "tuple_to_userset", "tupleset": "parent", "computed_userset": "viewer"},
                    ],
                },
            },
        }

    def test_inherited_objects_listed(self):
        # doc:1 has no direct viewer tuple, only a parent link to folder:root;
        # list_objects must still surface it via the rewrite rule.
        tups = [
            {"object": "folder:root", "relation": "viewer", "subject": "user:carol"},
            {"object": "doc:1", "relation": "parent", "subject": "folder:root"},
        ]
        res = run_scenario(self._ns(), tups, 16, [
            {"op": "list_objects", "object_type": "doc", "relation": "viewer", "subject": "user:carol"},
        ])
        self.assertEqual(res[0]["objects"], ["doc:1"])

    def test_subject_only_refs_enumerated_but_filtered_by_check(self):
        # folder:target only ever appears as a direct object reference inside
        # a subject; it is a candidate but has no viewer access, so it must
        # not be returned, while folder:root (allowed) is returned.
        tups = [
            {"object": "folder:root", "relation": "viewer", "subject": "user:carol"},
            {"object": "doc:1", "relation": "parent", "subject": "folder:target"},
        ]
        res = run_scenario(self._ns(), tups, 16, [
            {"op": "list_objects", "object_type": "folder", "relation": "viewer", "subject": "user:carol"},
        ])
        self.assertEqual(res[0]["objects"], ["folder:root"])

    def test_list_objects_sorted_deduped_and_blacklist_aware(self):
        ns = {
            "doc": {
                "banned": {"op": "this"},
                "viewer": {"op": "this"},
                "safe": {
                    "op": "exclusion",
                    "base": {"op": "computed_userset", "relation": "viewer"},
                    "subtract": {"op": "computed_userset", "relation": "banned"},
                },
            }
        }
        tups = [
            {"object": "doc:2", "relation": "viewer", "subject": "user:alice"},
            {"object": "doc:1", "relation": "viewer", "subject": "user:alice"},
            {"object": "doc:1", "relation": "viewer", "subject": "user:*"},
            {"object": "doc:3", "relation": "viewer", "subject": "user:alice"},
            {"object": "doc:3", "relation": "banned", "subject": "user:alice"},
        ]
        res = run_scenario(ns, tups, 16, [
            {"op": "list_objects", "object_type": "doc", "relation": "safe", "subject": "user:alice"},
        ])
        self.assertEqual(res[0]["objects"], ["doc:1", "doc:2"])

    def test_list_objects_no_candidates(self):
        ns = {"doc": {"viewer": {"op": "this"}}}
        res = run_scenario(ns, [], 16, [
            {"op": "list_objects", "object_type": "doc", "relation": "viewer", "subject": "user:alice"},
        ])
        self.assertEqual(res[0]["objects"], [])


if __name__ == "__main__":
    unittest.main()
