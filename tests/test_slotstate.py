import json
import unittest
from pathlib import Path

from slotstate import (
    SlotSchemaError,
    apply_turn,
    evaluate_case,
    replay_session,
)

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def initial_state(schema):
    return {
        "slots": {
            slot: {
                "value": None,
                "locked": False,
                "confidence": None,
                "source": None,
                "updated_turn": None,
            }
            for slot in sorted(schema)
        },
        "snapshots": {},
        "active_snapshots": [],
    }


def update_turn(turn_id, source, updates):
    return {
        "turn_id": turn_id,
        "action": "update",
        "source": source,
        "updates": updates,
    }


class BasicSlotStateTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(load_fixture("basic_slotstate.json"))
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ready"])
        self.assertEqual(r0["final_slots"]["city"]["value"], "Shanghai")
        self.assertEqual(r0["final_slots"]["guests"]["value"], 2)

    def test_strict_fixture(self):
        rep = evaluate_case(load_fixture("strict_slotstate.json"))
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ready"])
        self.assertEqual(r0["active_snapshots"], ["t1", "t2", "t4", "t5"])

        t1, t2, t3, t4, t5 = r0["turns"]
        self.assertEqual([e["status"] for e in t1["events"]], ["applied"] * 3)
        self.assertEqual(t1["missing_required"], ["tier"])

        # t2: destination is user-locked (force_override does not bypass the
        # lock), tier applies then is debounced, ticket_id clear is locked.
        self.assertEqual(
            [e["reason"] for e in t2["events"]],
            ["LOCKED_BY_USER", None, "LOW_CONFIDENCE_REJECTED", "LOCKED_BY_USER"],
        )
        self.assertEqual(t2["missing_required"], [])
        self.assertEqual(t3["events"][2]["reason"], "ITEM_NOT_FOUND")
        self.assertEqual(t4["restored_from"], "t2")
        self.assertEqual(t4["pruned_turns"], ["t3"])
        self.assertEqual(t5["events"][0]["status"], "applied")

        self.assertEqual(r0["final_slots"]["destination"]["value"], "Beijing")
        self.assertEqual(r0["final_slots"]["tier"]["value"], 2)
        self.assertEqual(r0["final_slots"]["items"]["value"], [])


class SchemaValidationTest(unittest.TestCase):
    def test_schema_must_be_non_empty_dict(self):
        for bad in (None, {}, [], "city"):
            with self.assertRaises(SlotSchemaError):
                replay_session(bad, [])

    def test_unknown_slot_type(self):
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "object"}}, [])

    def test_required_and_clearable_must_be_bool(self):
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "string", "required": 1}}, [])
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "string", "clearable": "no"}}, [])

    def test_string_length_bounds_must_be_sane(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                {"x": {"type": "string", "min_length": 5, "max_length": 2}}, []
            )
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "string", "min_length": -1}}, [])

    def test_numeric_bounds_must_be_ordered_and_finite(self):
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "integer", "min": 5, "max": 1}}, [])
        with self.assertRaises(SlotSchemaError):
            replay_session(
                {"x": {"type": "number", "max": float("inf")}}, []
            )

    def test_enum_requires_non_empty_values(self):
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "enum"}}, [])
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "enum", "values": []}}, [])

    def test_list_of_objects_requires_key_field_in_item_fields(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                {
                    "x": {
                        "type": "list_of_objects",
                        "key_field": "sku",
                        "item_fields": {"qty": "integer"},
                    }
                },
                [],
            )
        with self.assertRaises(SlotSchemaError):
            replay_session(
                {
                    "x": {
                        "type": "list_of_objects",
                        "key_field": "sku",
                        "item_fields": {"sku": "enum"},
                    }
                },
                [],
            )


class ConfigValidationTest(unittest.TestCase):
    def test_config_defaults(self):
        schema = {"x": {"type": "integer"}}
        rep = replay_session(
            schema,
            [update_turn("t1", "model", [{"slot": "x", "value": 1, "confidence": 0.5}])],
        )
        self.assertEqual(rep["final_slots"]["x"]["value"], 1)

    def test_unknown_config_key_rejected(self):
        with self.assertRaises(SlotSchemaError):
            replay_session({"x": {"type": "integer"}}, [], {"bogus": 1})

    def test_config_ranges(self):
        for bad in ({"confidence_margin": 1.5}, {"min_confidence": -0.1},
                    {"confidence_margin": True}, {"min_confidence": float("nan")}):
            with self.assertRaises(SlotSchemaError):
                replay_session({"x": {"type": "integer"}}, [], bad)


class TurnProtocolTest(unittest.TestCase):
    schema = {"city": {"type": "string"}}

    def test_duplicate_turn_id_rejected(self):
        turns = [
            update_turn("t1", "model", [{"slot": "city", "value": "A", "confidence": 0.9}]),
            update_turn("t1", "model", [{"slot": "city", "value": "B", "confidence": 0.9}]),
        ]
        with self.assertRaises(SlotSchemaError):
            replay_session(self.schema, turns)

    def test_empty_turn_id_rejected(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(self.schema, [update_turn(" ", "model", [])])

    def test_unknown_action_rejected(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema, [{"turn_id": "t1", "action": "reset"}]
            )

    def test_model_update_requires_confidence(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t1", "model", [{"slot": "city", "value": "A"}])],
            )

    def test_user_confirmed_defaults_confidence_to_one(self):
        rep = replay_session(
            self.schema,
            [update_turn("t1", "user_confirmed", [{"slot": "city", "value": "A"}])],
        )
        self.assertEqual(rep["final_slots"]["city"]["confidence"], 1.0)
        self.assertEqual(rep["final_slots"]["city"]["source"], "user_confirmed")

    def test_confidence_out_of_range_rejected(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t1", "model",
                             [{"slot": "city", "value": "A", "confidence": 1.2}])],
            )

    def test_unknown_slot_rejected(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t1", "model",
                             [{"slot": "nope", "value": "A", "confidence": 0.9}])],
            )

    def test_set_requires_value_key_present(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t1", "model",
                             [{"slot": "city", "op": "set", "confidence": 0.9}])],
            )

    def test_item_ops_require_object_list_slot(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                {"city": {"type": "string"}},
                [update_turn("t1", "model",
                             [{"slot": "city", "op": "delete_item", "key": "x",
                               "confidence": 0.9}])],
            )


class ValueValidationTest(unittest.TestCase):
    def test_wrong_scalar_types_rejected_before_state_mutation(self):
        schema = {
            "n": {"type": "integer"},
            "f": {"type": "number"},
            "b": {"type": "boolean"},
        }
        cases = [
            ("n", 1.5),
            ("n", True),
            ("f", True),
            ("f", float("inf")),
            ("b", 1),
        ]
        for slot, value in cases:
            with self.assertRaises(SlotSchemaError):
                replay_session(
                    schema,
                    [update_turn("t1", "model",
                                 [{"slot": slot, "value": value, "confidence": 0.9}])],
                )

    def test_bounds_and_lengths(self):
        schema = {
            "city": {"type": "string", "min_length": 2, "max_length": 4},
            "guests": {"type": "integer", "min": 1, "max": 4},
        }
        bad_values = [("city", ""), ("city", "X"), ("city", "ABCDE"),
                      ("guests", 0), ("guests", 5)]
        for slot, value in bad_values:
            with self.assertRaises(SlotSchemaError):
                replay_session(
                    schema,
                    [update_turn("t1", "model",
                                 [{"slot": slot, "value": value, "confidence": 0.9}])],
                )
        rep = replay_session(
            schema,
            [update_turn("t1", "model", [
                {"slot": "city", "value": "AB", "confidence": 0.9},
                {"slot": "guests", "value": 4, "confidence": 0.9},
            ])],
        )
        self.assertTrue(rep["ready"])

    def test_enum_uses_type_and_value(self):
        schema = {"tier": {"type": "enum", "values": [1, True, "vip"]}}
        # bool is a distinct JSON type and must not match the number 1
        for value in (True, 1, "vip"):
            rep = replay_session(
                schema,
                [update_turn("t1", "model",
                             [{"slot": "tier", "value": value, "confidence": 0.9}])],
            )
            self.assertEqual(rep["final_slots"]["tier"]["value"], value)
        # 1.0 is a JSON number equal to 1, so it is accepted
        rep = replay_session(
            schema,
            [update_turn("t1", "model",
                         [{"slot": "tier", "value": 1.0, "confidence": 0.9}])],
        )
        self.assertEqual(rep["final_slots"]["tier"]["value"], 1.0)
        for bad in ("1", False, "VIP", 2):
            with self.assertRaises(SlotSchemaError):
                replay_session(
                    schema,
                    [update_turn("t1", "model",
                                 [{"slot": "tier", "value": bad, "confidence": 0.9}])],
                )

    def test_enum_matching_is_not_truthiness_based(self):
        # enum [True] must not silently accept the integer 1.
        schema = {"flag": {"type": "enum", "values": [True]}}
        self.assertIs(
            replay_session(
                schema,
                [update_turn("t1", "model",
                             [{"slot": "flag", "value": True, "confidence": 0.9}])],
            )["final_slots"]["flag"]["value"],
            True,
        )
        with self.assertRaises(SlotSchemaError):
            replay_session(
                schema,
                [update_turn("t1", "model",
                             [{"slot": "flag", "value": 1, "confidence": 0.9}])],
            )


class ConfidenceArbitrationTest(unittest.TestCase):
    schema = {"city": {"type": "string"}}

    def test_lock_blocks_model_and_survives_high_confidence(self):
        rep = replay_session(
            self.schema,
            [
                update_turn("t1", "user_confirmed",
                            [{"slot": "city", "value": "Beijing"}]),
                update_turn("t2", "model",
                            [{"slot": "city", "value": "Nanjing",
                              "confidence": 1.0, "force_override": True}]),
            ],
        )
        self.assertEqual(
            rep["turns"][1]["events"][0]["reason"], "LOCKED_BY_USER"
        )
        self.assertEqual(rep["final_slots"]["city"]["value"], "Beijing")

    def test_lock_can_be_disabled_in_config(self):
        rep = replay_session(
            self.schema,
            [
                update_turn("t1", "user_confirmed",
                            [{"slot": "city", "value": "Beijing"}]),
                update_turn("t2", "model",
                            [{"slot": "city", "value": "Nanjing",
                              "confidence": 1.0}]),
            ],
            {"lock_on_user_confirmed": False},
        )
        self.assertEqual(
            rep["turns"][1]["events"][0]["status"], "applied"
        )
        self.assertEqual(rep["final_slots"]["city"]["value"], "Nanjing")
        self.assertFalse(rep["final_slots"]["city"]["locked"])

    def test_below_min_confidence(self):
        rep = replay_session(
            self.schema,
            [update_turn("t1", "model",
                         [{"slot": "city", "value": "A", "confidence": 0.3}])],
            {"min_confidence": 0.4},
        )
        self.assertEqual(
            rep["turns"][0]["events"][0]["reason"], "BELOW_MIN_CONFIDENCE"
        )
        self.assertIsNone(rep["final_slots"]["city"]["value"])

    def test_low_confidence_margin_boundary(self):
        # 0.5 + 0.1 == 0.6, so exactly at the current value it is allowed.
        schema = {"city": {"type": "string"}}
        rep = replay_session(
            schema,
            [
                update_turn("t1", "model",
                            [{"slot": "city", "value": "A", "confidence": 0.6}]),
                update_turn("t2", "model",
                            [{"slot": "city", "value": "B", "confidence": 0.5}]),
            ],
        )
        self.assertEqual(rep["turns"][1]["events"][0]["status"], "applied")
        rep = replay_session(
            schema,
            [
                update_turn("t1", "model",
                            [{"slot": "city", "value": "A", "confidence": 0.6}]),
                update_turn("t2", "model",
                            [{"slot": "city", "value": "B", "confidence": 0.49}]),
            ],
        )
        self.assertEqual(
            rep["turns"][1]["events"][0]["reason"], "LOW_CONFIDENCE_REJECTED"
        )

    def test_margin_boundary_is_inclusive(self):
        schema = {"city": {"type": "string"}}
        # new + margin == current is allowed; anything strictly below is not.
        rep = replay_session(
            schema,
            [
                update_turn("t1", "model",
                            [{"slot": "city", "value": "A", "confidence": 0.2}]),
                update_turn("t2", "model",
                            [{"slot": "city", "value": "B", "confidence": 0.1}]),
            ],
            {"confidence_margin": 0.1},
        )
        self.assertEqual(rep["turns"][1]["events"][0]["status"], "applied")
        rep = replay_session(
            schema,
            [
                update_turn("t1", "model",
                            [{"slot": "city", "value": "A", "confidence": 0.2000000001}]),
                update_turn("t2", "model",
                            [{"slot": "city", "value": "B", "confidence": 0.1}]),
            ],
            {"confidence_margin": 0.1},
        )
        self.assertEqual(
            rep["turns"][1]["events"][0]["reason"], "LOW_CONFIDENCE_REJECTED"
        )

    def test_force_override_skips_confidence_checks(self):
        rep = replay_session(
            self.schema,
            [
                update_turn("t1", "model",
                            [{"slot": "city", "value": "A", "confidence": 0.9}]),
                update_turn("t2", "model",
                            [{"slot": "city", "value": "B",
                              "confidence": 0.01, "force_override": True}]),
            ],
            {"min_confidence": 0.4},
        )
        self.assertEqual(rep["turns"][1]["events"][0]["status"], "applied")
        self.assertEqual(rep["final_slots"]["city"]["value"], "B")

    def test_not_clearable_rejected(self):
        schema = {"ticket_id": {"type": "string", "clearable": False}}
        rep = replay_session(
            schema,
            [
                update_turn("t1", "model",
                            [{"slot": "ticket_id", "value": "TK-1",
                              "confidence": 0.9}]),
                update_turn("t2", "model",
                            [{"slot": "ticket_id", "op": "clear",
                              "confidence": 0.9}]),
                update_turn("t3", "user_confirmed",
                            [{"slot": "ticket_id", "op": "set", "value": None}]),
            ],
        )
        self.assertEqual(
            rep["turns"][1]["events"][0]["reason"], "NOT_CLEARABLE"
        )
        self.assertEqual(
            rep["turns"][2]["events"][0]["reason"], "NOT_CLEARABLE"
        )
        self.assertEqual(rep["final_slots"]["ticket_id"]["value"], "TK-1")

    def test_lock_wins_over_not_clearable(self):
        # README fixes the rejection order: LOCKED_BY_USER before NOT_CLEARABLE.
        schema = {"ticket_id": {"type": "string", "clearable": False}}
        rep = replay_session(
            schema,
            [
                update_turn("t1", "user_confirmed",
                            [{"slot": "ticket_id", "value": "TK-1"}]),
                update_turn("t2", "model",
                            [{"slot": "ticket_id", "op": "clear",
                              "confidence": 0.9}]),
            ],
        )
        self.assertEqual(
            rep["turns"][1]["events"][0]["reason"], "LOCKED_BY_USER"
        )
        self.assertEqual(rep["final_slots"]["ticket_id"]["value"], "TK-1")

    def test_clear_unlocks_and_resets_confidence(self):
        schema = {"city": {"type": "string"}}
        rep = replay_session(
            schema,
            [
                update_turn("t1", "user_confirmed",
                            [{"slot": "city", "value": "A"}]),
                update_turn("t2", "user_confirmed",
                            [{"slot": "city", "op": "clear"}]),
                update_turn("t3", "model",
                            [{"slot": "city", "value": "B", "confidence": 0.2}]),
            ],
        )
        slot = rep["final_slots"]["city"]
        self.assertEqual(slot["value"], "B")
        self.assertFalse(slot["locked"])
        self.assertEqual(slot["confidence"], 0.2)

    def test_rejection_happens_before_write(self):
        # All validation happens up front, so a later bad update does not
        # leave the earlier valid update half-applied within one turn.
        with self.assertRaises(SlotSchemaError):
            replay_session(
                {"city": {"type": "string"}, "guests": {"type": "integer"}},
                [update_turn("t1", "model", [
                    {"slot": "city", "value": "A", "confidence": 0.9},
                    {"slot": "guests", "value": "two", "confidence": 0.9},
                ])],
            )


class ObjectListTest(unittest.TestCase):
    schema = {
        "items": {
            "type": "list_of_objects",
            "key_field": "sku",
            "item_fields": {"sku": "string", "qty": "integer", "note": "string"},
        }
    }

    def test_incremental_upsert_merges_by_key(self):
        rep = replay_session(
            self.schema,
            [
                update_turn("t1", "user_confirmed", [
                    {"slot": "items", "op": "upsert_item",
                     "value": {"sku": "A1", "qty": 2, "note": "keep"}},
                ]),
                update_turn("t2", "user_confirmed", [
                    {"slot": "items", "op": "upsert_item",
                     "value": {"sku": "A1", "qty": 5}},
                    {"slot": "items", "op": "upsert_item",
                     "value": {"sku": "B2", "qty": 1}},
                ]),
            ],
        )
        self.assertEqual(
            rep["final_slots"]["items"]["value"],
            [
                {"sku": "A1", "qty": 5, "note": "keep"},
                {"sku": "B2", "qty": 1},
            ],
        )

    def test_delete_item_and_item_not_found(self):
        rep = replay_session(
            self.schema,
            [
                update_turn("t1", "user_confirmed", [
                    {"slot": "items", "op": "upsert_item",
                     "value": {"sku": "A1", "qty": 2}},
                    {"slot": "items", "op": "upsert_item",
                     "value": {"sku": "B2", "qty": 1}},
                ]),
                update_turn("t2", "user_confirmed", [
                    {"slot": "items", "op": "delete_item", "key": "A1"},
                    {"slot": "items", "op": "delete_item", "key": "ZZ"},
                ]),
            ],
        )
        self.assertEqual(rep["final_slots"]["items"]["value"],
                         [{"sku": "B2", "qty": 1}])
        self.assertEqual(rep["turns"][1]["events"][1]["reason"], "ITEM_NOT_FOUND")
        # The rejected delete must not touch updated_turn.
        self.assertEqual(rep["final_slots"]["items"]["updated_turn"], "t2")

    def test_delete_from_empty_list_reports_item_not_found(self):
        rep = replay_session(
            self.schema,
            [update_turn("t1", "user_confirmed",
                         [{"slot": "items", "op": "delete_item", "key": "A1"}])],
        )
        self.assertEqual(rep["turns"][0]["events"][0]["reason"], "ITEM_NOT_FOUND")

    def test_whole_list_assignment_rejects_duplicate_keys(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t1", "user_confirmed", [
                    {"slot": "items", "op": "set", "value": [
                        {"sku": "A1", "qty": 1},
                        {"sku": "A1", "qty": 2},
                    ]},
                ])],
            )

    def test_item_field_types_are_enforced(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t1", "user_confirmed", [
                    {"slot": "items", "op": "upsert_item",
                     "value": {"sku": "A1", "qty": 1.5}},
                ])],
            )
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t1", "user_confirmed", [
                    {"slot": "items", "op": "upsert_item",
                     "value": {"sku": "A1", "qty": 1, "color": "red"}},
                ])],
            )
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [update_turn("t2", "user_confirmed", [
                    {"slot": "items", "op": "delete_item", "key": 5},
                ])],
            )

    def test_snapshots_are_isolated_from_later_mutation(self):
        state = initial_state(self.schema)
        apply_turn(state, self.schema, {},
                   update_turn("t1", "user_confirmed", [
                       {"slot": "items", "op": "upsert_item",
                        "value": {"sku": "A1", "qty": 2}},
                   ]))
        apply_turn(state, self.schema, {},
                   update_turn("t2", "user_confirmed", [
                       {"slot": "items", "op": "upsert_item",
                        "value": {"sku": "A1", "qty": 9}},
                   ]))
        self.assertEqual(
            state["snapshots"]["t1"]["items"]["value"],
            [{"sku": "A1", "qty": 2}],
        )
        self.assertEqual(
            state["snapshots"]["t2"]["items"]["value"],
            [{"sku": "A1", "qty": 9}],
        )


class SnapshotRollbackTest(unittest.TestCase):
    schema = {
        "city": {"type": "string", "required": True},
        "note": {"type": "string"},
    }

    def _base_turns(self):
        return [
            update_turn("t1", "model",
                        [{"slot": "city", "value": "A", "confidence": 0.9}]),
            update_turn("t2", "model",
                        [{"slot": "note", "value": "n2", "confidence": 0.9}]),
            update_turn("t3", "model",
                        [{"slot": "city", "value": "B", "confidence": 0.9}]),
        ]

    def test_rollback_restores_snapshot_and_prunes(self):
        rep = replay_session(
            self.schema,
            self._base_turns() + [
                {"turn_id": "t4", "action": "rollback", "target_turn_id": "t2"}
            ],
        )
        self.assertEqual(rep["final_slots"]["city"]["value"], "A")
        self.assertEqual(rep["final_slots"]["note"]["value"], "n2")
        self.assertEqual(rep["active_snapshots"], ["t1", "t2", "t4"])
        self.assertEqual(rep["turns"][3]["pruned_turns"], ["t3"])

    def test_rollback_to_inactive_snapshot_rejected(self):
        turns = self._base_turns() + [
            {"turn_id": "t4", "action": "rollback", "target_turn_id": "t2"},
            {"turn_id": "t5", "action": "rollback", "target_turn_id": "t3"},
        ]
        with self.assertRaises(SlotSchemaError):
            replay_session(self.schema, turns)

    def test_rollback_to_unknown_snapshot_rejected(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                [{"turn_id": "t1", "action": "rollback", "target_turn_id": "tX"}],
            )

    def test_rollback_to_self_rejected(self):
        with self.assertRaises(SlotSchemaError):
            replay_session(
                self.schema,
                self._base_turns() + [
                    {"turn_id": "t3", "action": "rollback", "target_turn_id": "t3"}
                ],
            )

    def test_reusing_pruned_turn_id_rejected(self):
        turns = self._base_turns() + [
            {"turn_id": "t4", "action": "rollback", "target_turn_id": "t2"},
            update_turn("t3", "model",
                        [{"slot": "note", "value": "again", "confidence": 0.9}]),
        ]
        with self.assertRaises(SlotSchemaError):
            replay_session(self.schema, turns)

    def test_rollback_clears_branch_and_required_status(self):
        schema = {"city": {"type": "string", "required": True}}
        rep = replay_session(
            schema,
            [
                update_turn("t1", "model",
                            [{"slot": "city", "value": "A", "confidence": 0.9}]),
                update_turn("t2", "model",
                            [{"slot": "city", "op": "clear", "confidence": 0.9}]),
                {"turn_id": "t3", "action": "rollback", "target_turn_id": "t1"},
            ],
        )
        self.assertEqual(rep["final_slots"]["city"]["value"], "A")
        self.assertTrue(rep["ready"])
        self.assertEqual(rep["turns"][2]["missing_required"], [])


class OutputContractTest(unittest.TestCase):
    schema = {"b": {"type": "integer"}, "a": {"type": "integer", "required": True}}
    turns = [
        update_turn("t1", "model",
                    [{"slot": "b", "value": 1, "confidence": 0.9}]),
        {"turn_id": "t2", "action": "rollback", "target_turn_id": "t1"},
    ]

    def test_final_fields_are_sorted_and_ready_flag(self):
        rep = replay_session(self.schema, self.turns)
        self.assertEqual(list(rep["final_slots"]), ["a", "b"])
        self.assertEqual(rep["missing_required"], ["a"])
        self.assertFalse(rep["ready"])
        self.assertEqual(rep["op"], "replay")
        self.assertEqual(rep["turns"][0]["action"], "update")
        self.assertEqual(rep["turns"][1]["action"], "rollback")

    def test_initial_slot_shape(self):
        rep = replay_session({"a": {"type": "integer"}}, [])
        self.assertEqual(
            rep["final_slots"]["a"],
            {"value": None, "locked": False, "confidence": None,
             "source": None, "updated_turn": None},
        )

    def test_case_requires_name_and_operations(self):
        for payload in ({}, {"name": " x ", "operations": []},
                        {"name": "x"}, {"name": "", "operations": [1]}):
            with self.assertRaises(SlotSchemaError):
                evaluate_case(payload)

    def test_unknown_operation_rejected(self):
        with self.assertRaises(SlotSchemaError):
            evaluate_case({"name": "x", "operations": [{"op": "diff"}]})

    def test_replay_operation_requires_schema_and_turns(self):
        with self.assertRaises(SlotSchemaError):
            evaluate_case({"name": "x", "operations": [{"op": "replay"}]})


if __name__ == "__main__":
    unittest.main()
