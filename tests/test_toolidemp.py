import json
import unittest
from pathlib import Path

from toolidemp import CaseError, evaluate_case, fingerprint

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {(r["id"], r["op"]): r for r in load("basic_toolidemp.json")["events"]}

    def test_replay_after_write(self):
        rows = self.rows
        self.assertEqual(rows[("w1", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("w2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("w2", "begin")]["replay_of"], "w1")
        self.assertEqual(rows[("w3", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("ghost", "finish")]["error"], "UNKNOWN_CALL")

    def test_read_replay_and_expiry(self):
        rows = self.rows
        self.assertEqual(rows[("r2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("r2", "begin")]["replay_of"], "r1")
        self.assertEqual(rows[("r3", "begin")]["decision"], "EXECUTE")
        self.assertTrue(rows[("r1", "finish")]["stored"])
        self.assertEqual(rows[("w1", "finish")]["bumped"], ["order:100"])

    def test_versions(self):
        self.assertEqual(load("basic_toolidemp.json")["versions"], {"order:100": 1, "order:200": 1})

    def test_empty_events_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "max_entries": 2, "tools": {"t": {"mode": "readonly", "ttl": 5}}, "events": []})


class StrictCaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = load("strict_toolidemp.json")
        cls.rows = {(r["id"], r["op"]): r for r in cls.report["events"]}

    def test_retry_storm(self):
        rows = self.rows
        self.assertEqual(rows[("s1", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("s2", "begin")]["decision"], None)
        self.assertEqual(rows[("s2", "begin")]["error"], "CONCURRENT_IN_FLIGHT")
        self.assertFalse(rows[("s1", "finish")]["stored"])
        self.assertEqual(rows[("s3", "begin")]["decision"], "EXECUTE")
        self.assertTrue(rows[("s3", "finish")]["stored"])
        self.assertEqual(rows[("s3", "finish")]["bumped"], ["order:100"])
        self.assertEqual(rows[("s4", "begin")]["decision"], None)
        self.assertEqual(rows[("s4", "begin")]["error"], "IDEMPOTENCY_FINGERPRINT_MISMATCH")
        self.assertEqual(rows[("s5", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("s5", "begin")]["replay_of"], "s3")

    def test_volatile_fields_share_fingerprint(self):
        rows = self.rows
        self.assertEqual(rows[("s1", "begin")]["fingerprint"], rows[("s2", "begin")]["fingerprint"])
        self.assertEqual(rows[("s3", "begin")]["fingerprint"], rows[("s5", "begin")]["fingerprint"])
        self.assertNotEqual(rows[("s3", "begin")]["fingerprint"], rows[("s4", "begin")]["fingerprint"])

    def test_read_invalidated_by_related_write(self):
        rows = self.rows
        self.assertEqual(rows[("r2", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("r3", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("q2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("q2", "begin")]["replay_of"], "q1")

    def test_rejected_is_replayed_not_reexecuted(self):
        rows = self.rows
        self.assertTrue(rows[("u3", "finish")]["stored"])
        self.assertEqual(rows[("u3", "finish")]["bumped"], [])
        self.assertEqual(rows[("u4", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("u4", "begin")]["replay_of"], "u3")

    def test_capacity_and_lru_eviction(self):
        rows = self.rows
        self.assertEqual(rows[("u2", "begin")]["evicted"], ["s3"])
        self.assertEqual(rows[("u3", "begin")]["evicted"], ["u1"])
        self.assertEqual(rows[("x1", "begin")]["evicted"], ["u2"])
        self.assertEqual(rows[("x2", "begin")]["evicted"], ["q1"])
        self.assertEqual(rows[("x3", "begin")]["evicted"], ["u3"])
        self.assertEqual(rows[("x4", "begin")]["decision"], None)
        self.assertEqual(rows[("x4", "begin")]["error"], "CAPACITY_EXHAUSTED")
        self.assertFalse(rows[("x1", "finish")]["stored"])

    def test_ttl_boundary(self):
        rows = self.rows
        self.assertEqual(rows[("q4", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("q4", "begin")]["replay_of"], "q3")
        self.assertEqual(rows[("q5", "begin")]["decision"], "EXECUTE")

    def test_versions(self):
        self.assertEqual(self.report["versions"], {"order:100": 2, "order:100/items": 1})


class FingerprintTest(unittest.TestCase):
    def test_jcs_number_canonicalization(self):
        self.assertEqual(fingerprint("t", {"a": 12.0}), fingerprint("t", {"a": 12}))
        self.assertEqual(fingerprint("t", {"a": -0.0}), fingerprint("t", {"a": 0}))
        self.assertEqual(fingerprint("t", {"a": 1e-6}), fingerprint("t", {"a": 0.000001}))
        self.assertNotEqual(fingerprint("t", {"a": 1}), fingerprint("t", {"a": True}))

    def test_key_order_and_tool_name(self):
        self.assertEqual(fingerprint("t", {"a": 1, "b": 2}), fingerprint("t", {"b": 2, "a": 1}))
        self.assertNotEqual(fingerprint("t", {"a": 1}), fingerprint("u", {"a": 1}))


class ValidationTest(unittest.TestCase):
    def base(self, **overrides):
        payload = {
            "name": "v",
            "max_entries": 2,
            "tools": {"w": {"mode": "mutating", "ttl": 10}, "r": {"mode": "readonly", "ttl": 10}},
            "events": [
                {"op": "begin", "id": "a", "at": 0, "tenant": "t", "tool": "w",
                 "key": "k", "args": {}, "resources": ["x"]},
            ],
        }
        payload.update(overrides)
        return payload

    def begin(self, **overrides):
        event = {"op": "begin", "id": "a", "at": 0, "tenant": "t", "tool": "w",
                 "key": "k", "args": {}, "resources": ["x"]}
        event.update(overrides)
        return event

    def test_non_finite_args_rejected(self):
        for bad in (float("inf"), float("nan")):
            with self.assertRaises(CaseError):
                evaluate_case(self.base(events=[self.begin(args={"amount": bad})]))

    def test_beyond_double_range_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case(self.base(events=[self.begin(args={"amount": 10 ** 400})]))

    def test_readonly_must_not_carry_key(self):
        event = self.begin(tool="r", key="k")
        with self.assertRaises(CaseError):
            evaluate_case(self.base(events=[event]))

    def test_mutating_requires_key(self):
        event = self.begin()
        del event["key"]
        with self.assertRaises(CaseError):
            evaluate_case(self.base(events=[event]))

    def test_decreasing_at_rejected(self):
        first = self.begin()
        second = self.begin(id="b", at=0)
        first["at"] = 1
        with self.assertRaises(CaseError):
            evaluate_case(self.base(events=[first, second]))

    def test_duplicate_begin_id_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case(self.base(events=[self.begin(), self.begin()]))

    def test_unknown_top_level_key_rejected(self):
        payload = self.base()
        payload["extra"] = True
        with self.assertRaises(CaseError):
            evaluate_case(payload)

    def test_bad_finish_status_rejected(self):
        finish = {"op": "finish", "id": "a", "at": 1, "status": "boom"}
        with self.assertRaises(CaseError):
            evaluate_case(self.base(events=[self.begin(), finish]))


if __name__ == "__main__":
    unittest.main()
