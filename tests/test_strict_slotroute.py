"""Regression tests for the strict_slotroute replay and the full
Redis-Cluster-style routing / epoch contract.

Run with: python3 -B -m unittest discover -s tests
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import slotroute_check  # noqa: E402
from slotroute import RouteError, crc16, evaluate_case, key_slot  # noqa: E402

FIXTURES = ROOT / "fixtures"

A = "07c37dfeb235213a872192d90877d0cd55635b91"  # 07c: 0-5460
B = "67ed2db8d677e59ec4a4cefb06858cf2a1a89fa1"  # 67ed: 5461-10922
C = "e7d1eecce10fd6bb5eb35b9f99a514335d9ba9ca"  # e7d: 10923-16382


def node(node_id, epoch=0, slots=None):
    return {"id": node_id, "config_epoch": epoch, "slots": slots or []}


def command(node_id, *keys):
    return {"op": "COMMAND", "node": node_id, "keys": list(keys)}


def run_case(nodes, ops, keys=None, name="synthetic"):
    doc = {"name": name, "nodes": nodes, "ops": ops}
    if keys is not None:
        doc["keys"] = keys
    return evaluate_case(doc)


def load_fixture(filename):
    return evaluate_case(json.loads((FIXTURES / filename).read_text(encoding="utf-8")))


class HashTagTest(unittest.TestCase):
    def test_reference_crc16_vector(self):
        self.assertEqual(crc16(b"123456789"), 0x31C3)

    def test_tag_between_first_open_and_first_close_after_it(self):
        # Both order keys share the "order" tag -> slot 16025.
        self.assertEqual(key_slot("{order}:1"), 16025)
        self.assertEqual(key_slot("{order}:2"), 16025)
        # A '}' before the '{' must not terminate the tag extraction:
        # the tag is "c" -> slot 7365 (the buggy parser returned slot 0).
        self.assertEqual(key_slot("a}b{c}"), 7365)
        self.assertEqual(key_slot("a}b{c}"), crc16(b"c") % 16384)

    def test_empty_braces_hash_whole_key(self):
        # "{}" has zero characters between the braces -> hash whole key.
        self.assertEqual(key_slot("x{}y"), crc16(b"x{}y") % 16384)
        self.assertEqual(key_slot("x{}y"), 16116)
        self.assertEqual(key_slot("{}abc"), crc16(b"{}abc") % 16384)

    def test_missing_closing_brace_hashes_whole_key(self):
        self.assertEqual(key_slot("{no-close"), crc16(b"{no-close") % 16384)
        # '}' precedes the only '{'; there is no closing '}' after it,
        # so the whole key "}{" is hashed.
        self.assertEqual(key_slot("}{"), crc16(b"}{") % 16384)

    def test_nested_braces_use_first_close_after_open(self):
        self.assertEqual(key_slot("{a{b}c}"), crc16(b"a{b") % 16384)

    def test_utf8_tag_bytes(self):
        tag = "{é}"
        self.assertEqual(key_slot(tag), crc16("é".encode("utf-8")) % 16384)

    def test_plain_keys_unchanged(self):
        self.assertEqual((key_slot("foo"), key_slot("bar")), (12182, 5061))
        self.assertEqual(key_slot("cart:8247"), 16383)


class StrictFixtureGoldenTest(unittest.TestCase):
    """The strict replay must exercise every reply kind in the contract."""

    @classmethod
    def setUpClass(cls):
        cls.report = load_fixture("strict_slotroute.json")

    def test_report_is_valid(self):
        self.assertTrue(self.report["valid"])
        self.assertIsNone(self.report["error"])
        self.assertEqual(self.report["name"], "strict_slotroute")
        command_count = sum(
            1 for op in json.loads((FIXTURES / "strict_slotroute.json").read_text())["ops"]
            if op["op"] == "COMMAND"
        )
        self.assertEqual(len(self.report["replies"]), command_count)
        self.assertEqual(len(self.report["replies"]), 14)

    def test_reply_sequence_matches_spec(self):
        expected = [
            ("OK", 7365, B),            # a}b{c} -> tag "c" served by 67ed
            ("OK", 16025, C),           # {order}:1/2 same tag, owner e7d
            ("CROSSSLOT", None, None),  # {order}:1 (16025) + foo (12182)
            ("TRYAGAIN", 16025, None), # multi-key, one key already moved
            ("ASK", 16025, B),          # moved single key on MIGRATING source
            ("MOVED", 16025, C),        # importer without ASKING -> owner
            ("OK", 16025, B),           # ASKING grants one-shot import service
            ("MOVED", 16025, C),        # ASKING token was consumed
            ("OK", 16025, B),           # fresh ASKING + same-tag multi-key
            ("ASK", 16025, B),          # second key moved -> ASK
            ("MOVED", 16025, B),        # after SETSLOT ownership moved to B
            ("OK", 16116, C),           # x{}y -> whole key, owned by e7d
            ("CLUSTERDOWN", 16383, None),  # slot 16383 unbound yet
            ("MOVED", 16383, A),        # CLAIM 07c ep9 bound 16383
        ]
        actual = [(r["reply"], r["slot"], r["node"]) for r in self.report["replies"]]
        self.assertEqual(actual, expected)

    def test_converged_snapshot(self):
        self.assertEqual(self.report["current_epoch"], 9)
        self.assertEqual(
            self.report["nodes"],
            [
                {"id": A, "config_epoch": 9, "slots": [[0, 5460], [16383, 16383]]},
                # Init epoch collision 5/5 between A and B is resolved:
                # the lexicographically larger id B bumps to max+1 = 6.
                {"id": B, "config_epoch": 6, "slots": [[5461, 10922]]},
                {"id": C, "config_epoch": 7, "slots": [[10923, 16382]]},
            ],
        )
        # SETSLOT completed the only migration, so no migration remains.
        self.assertEqual(self.report["migrations"], [])


class RoutingStateMachineTest(unittest.TestCase):
    def test_moved_and_ok_by_owner(self):
        report = run_case(
            [node(A, 1, [[0, 5460]]), node(B, 2, [[5461, 16383]])],
            [command(B, "bar"), command(A, "bar")],  # bar -> 5061 (A range)
        )
        self.assertEqual(
            [(r["reply"], r["slot"], r["node"]) for r in report["replies"]],
            [("MOVED", 5061, A), ("OK", 5061, A)],
        )

    def test_crossslot_rejected_before_routing(self):
        report = run_case(
            [node(A, 0, [[0, 16383]])],
            [command(A, "{order}:1", "foo")],  # 16025 vs 12182
        )
        self.assertEqual(report["replies"][0], {"reply": "CROSSSLOT", "slot": None, "node": None})

    def test_same_tag_multikey_accepted(self):
        report = run_case(
            [node(A, 0, [[0, 16383]])],
            [command(A, "{order}:1", "{order}:2")],
        )
        self.assertEqual(report["replies"][0], {"reply": "OK", "slot": 16025, "node": A})

    def test_ask_asking_one_shot_and_setslot(self):
        slot = key_slot("{order}:1")  # 16025
        a40, b40 = "a" * 40, "b" * 40
        report = run_case(
            [node(a40, 1, [[0, 16383]]), node(b40, 2, [])],
            [
                {"op": "MIGRATE", "slot": slot, "to": b40},
                {"op": "MOVEKEY", "key": "{order}:1"},
                command(a40, "{order}:1"),          # ASK to importer
                command(b40, "{order}:1"),          # no ASKING -> MOVED owner
                {"op": "ASKING", "node": b40},
                command(b40, "{order}:1"),          # ASKING -> OK
                command(b40, "{order}:1"),          # token consumed -> MOVED
                {"op": "SETSLOT", "slot": slot, "node": b40},
                command(a40, "{order}:1"),          # old owner -> MOVED new owner
            ],
            keys=["{order}:1", "{order}:2"],
        )
        self.assertEqual(
            [(r["reply"], r["slot"], r["node"]) for r in report["replies"]],
            [
                ("ASK", slot, b40),
                ("MOVED", slot, a40),
                ("OK", slot, b40),
                ("MOVED", slot, a40),
                ("MOVED", slot, b40),
            ],
        )
        self.assertEqual(report["migrations"], [])
        by_id = {n["id"]: n for n in report["nodes"]}
        self.assertEqual(by_id[b40]["slots"], [[slot, slot]])
        self.assertNotIn(slot, [s for rng in by_id[a40]["slots"] for s in range(rng[0], rng[1] + 1)])

    def test_multikey_partially_migrated_is_tryagain(self):
        slot = key_slot("t")
        a40, b40 = "a" * 40, "b" * 40
        report = run_case(
            [node(a40, 1, [[0, 16383]]), node(b40, 2, [])],
            [
                {"op": "MIGRATE", "slot": slot, "to": b40},
                {"op": "MOVEKEY", "key": "{t}:a"},
                command(a40, "{t}:a", "{t}:b"),
            ],
            keys=["{t}:a", "{t}:b"],
        )
        self.assertEqual(report["replies"][0], {"reply": "TRYAGAIN", "slot": slot, "node": None})

    def test_unbound_slot_is_clusterdown_then_claim_converges(self):
        a40, b40 = "a" * 40, "b" * 40
        report = run_case(
            [node(a40, 0, [[0, 100]]), node(b40, 0, [])],
            [
                command(a40, "foo"),  # foo -> 12182, uncovered
                {"op": "CLAIM", "node": b40, "config_epoch": 5, "slots": [[12182, 12182]]},
                command(a40, "foo"),
            ],
        )
        self.assertEqual(report["replies"][0], {"reply": "CLUSTERDOWN", "slot": 12182, "node": None})
        self.assertEqual(report["replies"][1], {"reply": "MOVED", "slot": 12182, "node": b40})
        by_id = {n["id"]: n for n in report["nodes"]}
        self.assertEqual(by_id[b40]["slots"], [[12182, 12182]])


class EpochConflictTest(unittest.TestCase):
    def test_init_collision_groups_resolved_ascending_to_distinct(self):
        a40, b40, c40 = "a" * 40, "b" * 40, "c" * 40
        report = run_case(
            [node(c40, 0, [[21, 30]]), node(b40, 5, [[11, 20]]), node(a40, 5, [[0, 10]])],
            [{"op": "ASKING", "node": a40}],
        )
        epochs = {n["id"]: n["config_epoch"] for n in report["nodes"]}
        self.assertEqual(len(set(epochs.values())), 3)
        # Smallest id keeps epoch 5; the larger colliding id bumps to max+1.
        self.assertEqual(epochs[a40], 5)
        self.assertEqual(epochs[b40], 6)
        self.assertEqual(epochs[c40], 0)
        self.assertEqual(report["current_epoch"], 6)

    def test_cascading_groups_processed_until_distinct(self):
        ids = [chr(ord("a") + i) * 40 for i in range(4)]
        report = run_case(
            [node(ids[0], 5), node(ids[1], 5), node(ids[2], 6), node(ids[3], 6)],
            [{"op": "ASKING", "node": ids[0]}],
        )
        epochs = [n["config_epoch"] for n in report["nodes"]]
        self.assertEqual(len(set(epochs)), 4)
        self.assertEqual(report["current_epoch"], max(epochs))

    def test_claim_creating_collision_is_resolved_after_claim(self):
        a40, b40 = "a" * 40, "b" * 40
        report = run_case(
            [node(a40, 0, [[0, 100]]), node(b40, 5, [[200, 300]])],
            [{"op": "CLAIM", "node": a40, "config_epoch": 5, "slots": [[0, 10]]}],
        )
        epochs = {n["id"]: n["config_epoch"] for n in report["nodes"]}
        self.assertEqual(epochs[a40], 5)
        self.assertEqual(epochs[b40], 6)
        self.assertEqual(len(set(epochs.values())), 2)

    def test_higher_epoch_claim_takes_slots(self):
        # Mirrors the basic fixture contract: a newer heartbeat with a
        # greater epoch moves the announced ranges to the claimant.
        a40, b40 = "a" * 40, "b" * 40
        report = run_case(
            [node(a40, 1, [[0, 5460]]), node(b40, 2, [[5461, 10922]])],
            [{"op": "CLAIM", "node": b40, "config_epoch": 4, "slots": [[0, 99]]}],
        )
        by_id = {n["id"]: n for n in report["nodes"]}
        self.assertEqual(by_id[b40]["config_epoch"], 4)
        self.assertEqual(by_id[b40]["slots"], [[0, 99], [5461, 10922]])
        self.assertEqual(by_id[a40]["slots"], [[100, 5460]])
        self.assertEqual(report["current_epoch"], 4)


class SchemaAndCliTest(unittest.TestCase):
    def _invoke_cli(self, path):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = slotroute_check.main([str(path)])
        return rc, json.loads(output.getvalue())

    def test_no_args_prints_usage_and_exits_2(self):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = slotroute_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", err.getvalue())

    def test_strict_fixture_cli_is_valid_array(self):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = slotroute_check.main([str(FIXTURES / "strict_slotroute.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(output.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["name"], "strict_slotroute")
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["replies"]), 14)

    def test_arguments_keep_order_and_zero_status(self):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = slotroute_check.main(
                [str(FIXTURES / "basic_slotroute.json"), str(FIXTURES / "strict_slotroute.json")]
            )
        self.assertEqual(rc, 0)
        reports = json.loads(output.getvalue())
        self.assertEqual([r["name"] for r in reports], ["basic_slotroute", "strict_slotroute"])

    def test_invalid_schema_reported_with_null_fields_and_exit_1(self):
        doc = {
            "name": "bad-overlap",
            "nodes": [
                {"id": A, "config_epoch": 0, "slots": [[0, 10]]},
                {"id": B, "config_epoch": 0, "slots": [[5, 20]]},
            ],
            "ops": [{"op": "ASKING", "node": A}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            rc, reports = self._invoke_cli(path)
        self.assertEqual(rc, 1)
        report = reports[0]
        self.assertFalse(report["valid"])
        self.assertIsNotNone(report["error"])
        for field in ("replies", "current_epoch", "nodes", "migrations"):
            self.assertIsNone(report[field])

    def test_malformed_json_reported_and_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.json"
            path.write_text("{not valid json", encoding="utf-8")
            rc, reports = self._invoke_cli(path)
        self.assertEqual(rc, 1)
        self.assertFalse(reports[0]["valid"])

    def test_route_error_on_bad_documents(self):
        bad_docs = [
            [],
            {"name": "", "nodes": [node(A)], "ops": [{"op": "ASKING", "node": A}]},
            {"name": "x", "nodes": [{"id": "Z" * 40, "ops": []}], "ops": []},
            {"name": "x", "nodes": [{"id": A, "config_epoch": -1}],
             "ops": [{"op": "ASKING", "node": A}]},
            {"name": "x", "nodes": [{"id": A, "slots": [[10, 1]]}],
             "ops": [{"op": "ASKING", "node": A}]},
            {"name": "x", "nodes": [node(A)], "ops": [{"op": "NOPE"}]},
            {"name": "x", "nodes": [node(A)], "ops": [command("unknown-node", "foo")]},
        ]
        for doc in bad_docs:
            with self.assertRaises(RouteError):
                evaluate_case(doc)

    def test_migrate_preconditions_raise_route_error(self):
        # Slot without an owner.
        with self.assertRaises(RouteError):
            run_case(
                [node(A, 0, [[0, 100]])],
                [{"op": "MIGRATE", "slot": 12182, "to": B}],
            )
        # MOVEKEY for a slot that is not migrating.
        with self.assertRaises(RouteError):
            run_case(
                [node(A, 0, [[0, 16383]])],
                [{"op": "MOVEKEY", "key": "foo"}],
                keys=["foo"],
            )
        # Double MIGRATE.
        with self.assertRaises(RouteError):
            run_case(
                [node(A, 0, [[0, 16383]]), node(B, 0, [])],
                [
                    {"op": "MIGRATE", "slot": 12182, "to": B},
                    {"op": "MIGRATE", "slot": 12182, "to": B},
                ],
            )


if __name__ == "__main__":
    unittest.main()

