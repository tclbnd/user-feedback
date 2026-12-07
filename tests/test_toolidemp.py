import json
import unittest
from pathlib import Path

from toolidemp import CaseError, evaluate_case
from toolidemp.engine import fingerprint

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def rows_of(report):
    return {(r["id"], r["op"]): r for r in report["events"]}


# --- Inline case builders -------------------------------------------------

def mutating(tool="refund", ttl=100):
    return {tool: {"mode": "mutating", "ttl": ttl},
            "get": {"mode": "readonly", "ttl": 30}}


def call(cid, at, tool, key=None, args=None, resources=None, tenant="acme"):
    event = {"op": "begin", "id": cid, "at": at, "tenant": tenant,
             "tool": tool, "args": args or {}, "resources": resources or []}
    if key is not None:
        event["key"] = key
    return event


def finish(cid, at, status="ok", result=None):
    event = {"op": "finish", "id": cid, "at": at, "status": status}
    if result is not None:
        event["result"] = result
    return event


def case(events, tools=None, max_entries=8, volatile=None):
    payload = {"name": "unit", "max_entries": max_entries,
               "tools": tools or mutating(), "events": events}
    if volatile is not None:
        payload["volatile_fields"] = volatile
    return payload


# --- Fixture-driven checks ------------------------------------------------

class BasicCaseTest(unittest.TestCase):
    def test_replay_after_write(self):
        rows = rows_of(load("basic_toolidemp.json"))
        self.assertEqual(rows[("w1", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("w2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("w2", "begin")]["replay_of"], "w1")
        self.assertEqual(rows[("w3", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("ghost", "finish")]["error"], "UNKNOWN_CALL")
        self.assertEqual(rows[("ghost", "finish")]["stored"], False)

    def test_versions(self):
        self.assertEqual(load("basic_toolidemp.json")["versions"],
                         {"order:100": 1, "order:200": 1})

    def test_empty_events_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "max_entries": 2,
                           "tools": {"t": {"mode": "readonly", "ttl": 5}},
                           "events": []})


class StrictFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = rows_of(load("strict_toolidemp.json"))
        cls.report = load("strict_toolidemp.json")

    def test_retry_storm_decisions(self):
        rows = self.rows
        # First attempt executes; a same-key retry while it is in flight is
        # rejected explicitly rather than overwriting the original entry.
        self.assertEqual(rows[("s1", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("s2", "begin")]["error"],
                         "IDEMPOTENCY_FINGERPRINT_MISMATCH")
        self.assertIsNone(rows[("s2", "begin")]["decision"])
        # Transient failure frees the key so the identical retry executes.
        self.assertFalse(rows[("s1", "finish")]["stored"])
        self.assertEqual(rows[("s3", "begin")]["decision"], "EXECUTE")
        self.assertTrue(rows[("s3", "finish")]["stored"])
        # Same key, different payload (notify 1 vs true) is a mismatch;
        # identical payload (only the volatile "attempt" differs) replays.
        self.assertEqual(rows[("s4", "begin")]["error"],
                         "IDEMPOTENCY_FINGERPRINT_MISMATCH")
        self.assertEqual(rows[("s5", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("s5", "begin")]["replay_of"], "s3")

    def test_volatile_fields_are_stripped_before_fingerprinting(self):
        rows = self.rows
        self.assertEqual(rows[("s1", "begin")]["fingerprint"],
                         rows[("s3", "begin")]["fingerprint"])
        self.assertEqual(rows[("s3", "begin")]["fingerprint"],
                         rows[("s5", "begin")]["fingerprint"])

    def test_reads_reread_after_related_writes(self):
        rows = self.rows
        self.assertEqual(rows[("r1", "begin")]["decision"], "EXECUTE")
        # u1 writes order:100, an ancestor of the read's order:100/items.
        self.assertEqual(rows[("r2", "begin")]["decision"], "EXECUTE")
        # u2 writes order:100/items directly; r3 must read again too.
        self.assertEqual(rows[("r3", "begin")]["decision"], "EXECUTE")

    def test_business_rejection_is_replayable_but_does_not_bump(self):
        rows = self.rows
        self.assertTrue(rows[("u3", "finish")]["stored"])
        self.assertEqual(rows[("u3", "finish")]["bumped"], [])
        self.assertEqual(rows[("u4", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("u4", "begin")]["replay_of"], "u3")

    def test_capacity_eviction_and_exhaustion(self):
        rows = self.rows
        # max_entries = 4; only terminal entries are LRU-evicted.
        self.assertEqual(rows[("u2", "begin")]["evicted"], ["s3"])
        self.assertEqual(rows[("u3", "begin")]["evicted"], ["u1"])
        self.assertEqual(rows[("x1", "begin")]["evicted"], ["u2"])
        self.assertEqual(rows[("x2", "begin")]["evicted"], ["q1"])
        self.assertEqual(rows[("x3", "begin")]["evicted"], ["u3"])
        # Four in-flight entries, no terminal victim left.
        self.assertEqual(rows[("x4", "begin")]["error"], "CAPACITY_EXHAUSTED")
        # x1's transient error frees a slot again.
        self.assertFalse(rows[("x1", "finish")]["stored"])
        self.assertEqual(rows[("q3", "begin")]["decision"], "EXECUTE")

    def test_ttl_expiry_boundary(self):
        rows = self.rows
        # q3 finishes at 28 with ttl 30 -> expires at 58.
        self.assertEqual(rows[("q4", "begin")]["decision"], "REPLAY")  # at 57
        self.assertEqual(rows[("q4", "begin")]["replay_of"], "q3")
        # At exactly 58 the entry is due and removed, so q5 re-executes.
        self.assertEqual(rows[("q5", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("q5", "begin")]["evicted"], [])

    def test_only_ok_writes_count_as_writes(self):
        self.assertEqual(self.report["versions"],
                         {"order:100": 2, "order:100/items": 1})


# --- Unit-level semantics -------------------------------------------------

class FingerprintTest(unittest.TestCase):
    def test_known_answer_jcs_sha256(self):
        self.assertEqual(
            fingerprint("create_order", {"sku": "A1"}),
            "c9fafc67f766b5354f9bdbc1a885f89e2ff64a6278731dd4eb36bb49e5cef169")

    def test_key_order_does_not_change_fingerprint(self):
        self.assertEqual(fingerprint("t", {"a": 1, "b": 2}),
                         fingerprint("t", {"b": 2, "a": 1}))

    def test_numeric_and_boolean_shapes_are_distinct(self):
        # JCS keeps 12 and 12.0, true and 1 apart.
        self.assertNotEqual(fingerprint("t", {"n": 12}),
                            fingerprint("t", {"n": 12.0}))
        self.assertNotEqual(fingerprint("t", {"n": True}),
                            fingerprint("t", {"n": 1}))


class RetrySemanticsTest(unittest.TestCase):
    def test_same_key_concurrent_in_flight(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1", {"amount": 1}),
            call("w2", 1, "refund", "k1", {"amount": 1}),
            finish("w1", 2),
            call("w3", 3, "refund", "k1", {"amount": 1}),
        ]))
        rows = rows_of(report)
        self.assertEqual(rows[("w1", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("w2", "begin")]["error"], "CONCURRENT_IN_FLIGHT")
        self.assertIsNone(rows[("w2", "begin")]["decision"])
        self.assertEqual(rows[("w2", "begin")]["evicted"], [])
        # After completion, the retry with the same key replays.
        self.assertEqual(rows[("w3", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("w3", "begin")]["replay_of"], "w1")

    def test_fingerprint_mismatch_is_rejected_in_any_state(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1", {"amount": 1}),
            call("w2", 1, "refund", "k1", {"amount": 2}),
            finish("w1", 2),
            call("w3", 3, "refund", "k1", {"amount": 2}),
        ]))
        rows = rows_of(report)
        self.assertEqual(rows[("w2", "begin")]["error"],
                         "IDEMPOTENCY_FINGERPRINT_MISMATCH")
        self.assertEqual(rows[("w3", "begin")]["error"],
                         "IDEMPOTENCY_FINGERPRINT_MISMATCH")
        self.assertEqual(rows[("w3", "begin")]["replay_of"], None)

    def test_transient_error_allows_retry_and_does_not_store(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1", resources=["order:1"]),
            finish("w1", 1, "transient_error"),
            call("w2", 2, "refund", "k1", resources=["order:1"]),
            finish("w2", 3),
        ]))
        rows = rows_of(report)
        self.assertFalse(rows[("w1", "finish")]["stored"])
        self.assertEqual(rows[("w2", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("w2", "begin")]["replay_of"], None)
        self.assertEqual(report["versions"], {"order:1": 1})

    def test_rejected_write_stays_for_replay_without_version_bump(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1", resources=["order:1"]),
            finish("w1", 1, "rejected", {"reason": "locked"}),
            call("w2", 2, "refund", "k1", resources=["order:1"]),
        ]))
        rows = rows_of(report)
        self.assertTrue(rows[("w1", "finish")]["stored"])
        self.assertEqual(rows[("w1", "finish")]["bumped"], [])
        self.assertEqual(rows[("w2", "begin")]["decision"], "REPLAY")
        self.assertEqual(report["versions"], {})

    def test_duplicate_resources_bump_once(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1",
                 resources=["order:1", "order:1", "order:2"]),
            finish("w1", 1),
        ]))
        row = rows_of(report)[("w1", "finish")]
        self.assertEqual(row["bumped"], ["order:1", "order:2"])
        self.assertEqual(report["versions"], {"order:1": 1, "order:2": 1})

    def test_tenant_and_key_partitioning(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1", {"amount": 1}, tenant="a"),
            finish("w1", 1),
            call("w2", 2, "refund", "k1", {"amount": 1}, tenant="b"),
            call("w3", 3, "refund", "k2", {"amount": 1}, tenant="a"),
        ]))
        decisions = {cid: rows_of(report)[(cid, "begin")]["decision"]
                     for cid in ("w1", "w2", "w3")}
        self.assertEqual(decisions, {"w1": "EXECUTE", "w2": "EXECUTE",
                                     "w3": "EXECUTE"})


class ReadCacheTest(unittest.TestCase):
    def _tools(self):
        return {"get": {"mode": "readonly", "ttl": 30},
                "refund": {"mode": "mutating", "ttl": 100}}

    def test_read_replay_then_reread_after_descendant_write(self):
        report = evaluate_case(case([
            call("r1", 0, "get", args={"id": 1}, resources=["order:1"]),
            finish("r1", 1),
            call("r2", 2, "get", args={"id": 1}, resources=["order:1"]),
            call("w1", 3, "refund", "k1", resources=["order:1/items"]),
            finish("w1", 4),
            call("r3", 5, "get", args={"id": 1}, resources=["order:1"]),
        ], tools=self._tools()))
        rows = rows_of(report)
        self.assertEqual(rows[("r1", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("r2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("r3", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("r3", "begin")]["replay_of"], None)

    def test_unrelated_resource_keeps_read_replay(self):
        report = evaluate_case(case([
            call("r1", 0, "get", args={"id": 1}, resources=["order:1"]),
            finish("r1", 1),
            call("w1", 2, "refund", "k1", resources=["order:2"]),
            finish("w1", 3),
            call("r2", 4, "get", args={"id": 1}, resources=["order:1"]),
        ], tools=self._tools()))
        self.assertEqual(rows_of(report)[("r2", "begin")]["decision"], "REPLAY")

    def test_hierarchy_prefix_is_not_a_hierarchy_match(self):
        # "order:1" must not be treated as related to "order:100".
        report = evaluate_case(case([
            call("r1", 0, "get", args={"id": 1}, resources=["order:1"]),
            finish("r1", 1),
            call("w1", 2, "refund", "k1", resources=["order:100"]),
            finish("w1", 3),
            call("r2", 4, "get", args={"id": 1}, resources=["order:1"]),
        ], tools=self._tools()))
        self.assertEqual(rows_of(report)[("r2", "begin")]["decision"], "REPLAY")

    def test_in_flight_read_invalidated_on_finish_is_not_stored(self):
        report = evaluate_case(case([
            call("r1", 0, "get", args={"id": 1}, resources=["order:1"]),
            call("w1", 1, "refund", "k1", resources=["order:1"]),
            finish("w1", 2),
            finish("r1", 3),
            call("r2", 4, "get", args={"id": 1}, resources=["order:1"]),
        ], tools=self._tools()))
        rows = rows_of(report)
        # The in-flight read is retained until its own finish, then dropped.
        self.assertFalse(rows[("r1", "finish")]["stored"])
        self.assertEqual(rows[("r2", "begin")]["decision"], "EXECUTE")

    def test_transient_read_finish_frees_slot_for_retry(self):
        report = evaluate_case(case([
            call("r1", 0, "get", args={"id": 1}),
            finish("r1", 1, "transient_error"),
            call("r2", 2, "get", args={"id": 1}),
        ], tools=self._tools()))
        rows = rows_of(report)
        self.assertFalse(rows[("r1", "finish")]["stored"])
        self.assertEqual(rows[("r2", "begin")]["decision"], "EXECUTE")

    def test_read_ttl_expiry(self):
        report = evaluate_case(case([
            call("r1", 0, "get", args={"id": 1}),
            finish("r1", 0),
            call("r2", 29, "get", args={"id": 1}),
            call("r3", 30, "get", args={"id": 1}),
        ], tools=self._tools()))
        rows = rows_of(report)
        self.assertEqual(rows[("r2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("r3", "begin")]["decision"], "EXECUTE")


class EvictionTest(unittest.TestCase):
    def test_lru_order_uses_only_execute_and_replay(self):
        # max_entries 2: w1, w2 fill the cache; replaying w1 moves it to the
        # back, so w2 is the victim when w3 needs a slot.
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1"),
            finish("w1", 1),
            call("w2", 2, "refund", "k2"),
            finish("w2", 3),
            call("w1b", 4, "refund", "k1"),
            call("w3", 5, "refund", "k3"),
        ], max_entries=2))
        rows = rows_of(report)
        self.assertEqual(rows[("w1b", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("w3", "begin")]["evicted"], ["w2"])

    def test_in_flight_entries_are_never_evicted(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1"),
            call("w2", 1, "refund", "k2"),
            call("w3", 2, "refund", "k3"),
        ], max_entries=2))
        self.assertEqual(rows_of(report)[("w3", "begin")]["error"],
                         "CAPACITY_EXHAUSTED")


class ValidationTest(unittest.TestCase):
    def _valid(self):
        return case([call("w1", 0, "refund", "k1"), finish("w1", 1)])

    def test_non_finite_numbers_invalidate_file(self):
        for raw in ('{"n": NaN}', '{"n": Infinity}', '{"n": -Infinity}'):
            with self.subTest(raw=raw):
                payload = self._valid()
                payload["events"][0]["args"] = json.loads(raw)
                with self.assertRaises(CaseError):
                    evaluate_case(payload)

    def test_integer_beyond_double_range_invalidates_file(self):
        payload = self._valid()
        payload["events"][0]["args"] = {"n": 10 ** 400}
        with self.assertRaises(CaseError):
            evaluate_case(payload)
        # Integers inside the double range are accepted.
        payload["events"][0]["args"] = {"n": 2 ** 53}
        evaluate_case(payload)

    def test_mutating_calls_require_key_and_readonly_forbid_it(self):
        with self.assertRaises(CaseError):
            evaluate_case(case([call("w1", 0, "refund")]))
        with self.assertRaises(CaseError):
            evaluate_case(case([call("r1", 0, "get", key="k9")],
                               tools={"get": {"mode": "readonly", "ttl": 5}}))

    def test_clocks_must_be_non_decreasing(self):
        with self.assertRaises(CaseError):
            evaluate_case(case([call("w1", 5, "refund", "k1"),
                                call("w2", 4, "refund", "k2")]))

    def test_volatile_fields_config_is_validated(self):
        with self.assertRaises(CaseError):
            evaluate_case(case([call("w1", 0, "refund", "k1")],
                               volatile=["ok", 3]))

    def test_custom_volatile_fields_are_stripped(self):
        report = evaluate_case(case([
            call("w1", 0, "refund", "k1", {"amount": 1, "attempt": 1}),
            finish("w1", 1),
            call("w2", 2, "refund", "k1", {"amount": 1, "attempt": 9}),
        ], volatile=["trace_id", "attempt"]))
        rows = rows_of(report)
        self.assertEqual(rows[("w2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("w1", "begin")]["fingerprint"],
                         rows[("w2", "begin")]["fingerprint"])


if __name__ == "__main__":
    unittest.main()
