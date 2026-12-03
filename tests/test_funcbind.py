"""Unit tests for funcbind: binding security, recursion limits and redaction."""
import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Allow direct execution (`python3 tests/test_funcbind.py`) as well as
# `python3 -m unittest tests.test_funcbind` from the repository root.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from funcbind import BindSchemaError, bind_tool_call, evaluate_case, measure_payload, redact_payload  # noqa: E402

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def error_codes(result):
    return [e["code"] for e in result["errors"]]


def error_pairs(result):
    return [(e["code"], e["path"]) for e in result["errors"]]


def make_tool(params, **extra):
    tool = {"name": extra.pop("name", "demo_tool"), "params": params}
    tool.update(extra)
    return tool


def bind(params, raw_args, runtime_context=None, policy="reject", **tool_extra):
    return bind_tool_call(make_tool(params, **tool_extra), raw_args, runtime_context, policy)


class BasicFuncBindTest(unittest.TestCase):
    def test_basic_bind_and_redaction(self):
        case = load_fixture("basic_bind.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        r0 = report["results"][0]
        self.assertTrue(r0["ok"], r0["errors"])
        self.assertEqual(r0["bound_args"]["limit"], 10)
        self.assertEqual(r0["bound_args"]["tenant_id"], "t-01")
        self.assertEqual(r0["audit_args"]["api_key"], "***")
        self.assertEqual(r0["bound_args"]["api_key"], "k-alpha-999")
        self.assertEqual(r0["redacted_paths"], ["api_key"])
        # Audit copy must be independent of the bound result.
        self.assertIsNot(r0["audit_args"], r0["bound_args"])

    def test_basic_batch_bind(self):
        case = load_fixture("basic_bind.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertEqual(r1["summary"]["total"], 1)
        self.assertEqual(r1["summary"]["accepted"], 1)
        self.assertEqual(r1["calls"][0]["bound_args"]["auth_user"], "svc-bot")


class StrictFixtureAuditTest(unittest.TestCase):
    """The audited fixtures/strict_bind.json must expose every planted issue."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(load_fixture("strict_bind.json"))
        cls.results = cls.report["results"]

    def test_case_document_is_valid_but_calls_report_findings(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        # The whole report must serialize as strict JSON (no NaN/Infinity).
        json.dumps(self.report, allow_nan=False)

    def test_reject_override_fails_with_alert(self):
        r = self.results[0]
        self.assertFalse(r["ok"])
        self.assertEqual(error_codes(r), ["INJECTED_PARAM_OVERRIDE"])
        self.assertEqual(r["errors"][0]["path"], "tenant_id")
        self.assertEqual(r["security_alerts"], [
            {"code": "INJECTED_PARAM_OVERRIDE", "param": "tenant_id", "policy": "reject"}
        ])
        self.assertIsNone(r["bound_args"])
        self.assertIsNone(r["audit_args"])
        self.assertEqual(r["redacted_paths"], [])

    def test_strip_override_uses_context_and_keeps_alert(self):
        r = self.results[1]
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["security_alerts"], [
            {"code": "INJECTED_PARAM_OVERRIDE", "param": "tenant_id", "policy": "strip"}
        ])
        self.assertEqual(r["bound_args"]["tenant_id"], "tenant-prod")
        self.assertEqual(r["bound_args"]["db_scope"], "ro-orders")
        self.assertNotIn("evil-tenant", json.dumps(r["bound_args"], ensure_ascii=False))

    def test_strip_drops_spoofed_key_from_raw_args(self):
        case = load_fixture("strict_bind.json")
        raw = case["operations"][1]["raw_args"]
        self.assertIn("tenant_id", raw)
        evaluate_case(case)
        self.assertNotIn("tenant_id", raw)

    def test_bool_float_nonfinite_and_extra_all_reported(self):
        r = self.results[2]
        self.assertFalse(r["ok"])
        self.assertEqual(error_codes(r), [
            "UNKNOWN_PARAM", "NON_FINITE_NUMBER", "TYPE_MISMATCH",
        ])
        by_path = {e["path"]: e["code"] for e in r["errors"]}
        self.assertEqual(by_path["extra_flag"], "UNKNOWN_PARAM")
        self.assertEqual(by_path["threshold"], "NON_FINITE_NUMBER")
        self.assertEqual(by_path["top_k"], "TYPE_MISMATCH")
        self.assertEqual(r["metrics"], {"depth": 1, "bytes": None})

    def test_webhook_nested_default_and_redaction_rules(self):
        r = self.results[3]
        self.assertTrue(r["ok"], r["errors"])
        # Nested default is filled.
        self.assertEqual(r["bound_args"]["credentials"]["region"], "ap-east")
        # Concrete paths sorted lexicographically; null header omitted.
        self.assertEqual(r["redacted_paths"], [
            "credentials.token",
            "headers.0.authorization",
            "headers.1.authorization",
        ])
        audit = r["audit_args"]
        self.assertEqual(audit["credentials"]["token"], "***9988")
        self.assertEqual(audit["headers"][0]["authorization"], "***4321")
        self.assertEqual(audit["headers"][1]["authorization"], "***")  # len == keep_last
        self.assertIsNone(audit["headers"][2]["authorization"])
        # Bound result must remain the original, unredacted payload.
        self.assertEqual(r["bound_args"]["credentials"]["token"], "tok-live-9988")
        self.assertEqual(r["bound_args"]["headers"][0]["authorization"], "Bearer secret-4321")
        self.assertEqual(r["bound_args"]["headers"][1]["authorization"], "abcd")
        self.assertIsNone(r["bound_args"]["headers"][2]["authorization"])

    def test_depth_limit_tripped(self):
        r = self.results[4]
        self.assertFalse(r["ok"])
        self.assertIn("MAX_DEPTH_EXCEEDED", error_codes(r))
        self.assertEqual(r["metrics"], {"depth": 4, "bytes": 24})

    def test_utf8_byte_limit_tripped(self):
        r = self.results[5]
        self.assertFalse(r["ok"])
        self.assertIn("MAX_BYTES_EXCEEDED", error_codes(r))
        self.assertEqual(r["metrics"]["depth"], 1)
        self.assertEqual(r["metrics"]["bytes"], 41)  # 10 CJK chars * 3 + framing

    def test_batch_isolation_summary_and_unknown_tool(self):
        batch = self.results[6]
        self.assertEqual(batch["op"], "batch_bind")
        calls = batch["calls"]
        self.assertEqual([c["call_id"] for c in calls], ["b1", "b2", "b3"])
        self.assertTrue(calls[0]["ok"])
        self.assertEqual(calls[0]["bound_args"]["tenant_id"], "t1")
        self.assertFalse(calls[1]["ok"])
        self.assertIn("INJECTED_PARAM_OVERRIDE", error_codes(calls[1]))
        self.assertEqual(len(calls[1]["security_alerts"]), 1)
        self.assertFalse(calls[2]["ok"])
        self.assertEqual(error_codes(calls[2]), ["UNKNOWN_TOOL"])
        self.assertEqual(batch["summary"], {
            "total": 3, "accepted": 1, "rejected": 2, "security_alerts": 1,
        })


class StrictTypeTest(unittest.TestCase):
    def test_integer_rejects_bool_and_float(self):
        params = [{"name": "n", "type": "integer", "required": True}]
        self.assertTrue(bind(params, {"n": 1})["ok"])
        for bad in (True, False, 1.0, 0.0, "1"):
            r = bind(params, {"n": bad})
            self.assertFalse(r["ok"], bad)
            self.assertEqual(error_codes(r), ["TYPE_MISMATCH"], bad)
        r = bind(params, {"n": None})
        self.assertEqual(error_codes(r), ["TYPE_MISMATCH"])

    def test_boolean_accepts_only_bool(self):
        params = [{"name": "b", "type": "boolean", "required": True}]
        self.assertTrue(bind(params, {"b": True})["ok"])
        self.assertTrue(bind(params, {"b": False})["ok"])
        self.assertEqual(error_codes(bind(params, {"b": 1})), ["TYPE_MISMATCH"])
        self.assertEqual(error_codes(bind(params, {"b": 0})), ["TYPE_MISMATCH"])

    def test_number_accepts_int_float_but_not_bool_or_nonfinite(self):
        params = [{"name": "x", "type": "number", "required": True}]
        for good in (0, 1, -3, 1.5, 0.0, 1e3):
            self.assertTrue(bind(params, {"x": good})["ok"], good)
        for bad in (math.inf, -math.inf, math.nan):
            r = bind(params, {"x": bad})
            self.assertEqual(error_codes(r), ["NON_FINITE_NUMBER"], bad)
        self.assertEqual(error_codes(bind(params, {"x": True})), ["TYPE_MISMATCH"])
        self.assertEqual(error_codes(bind(params, {"x": "1.5"})), ["TYPE_MISMATCH"])

    def test_enum_uses_strict_type_equality(self):
        bool_enum = [{"name": "b", "type": "boolean", "enum": [True, False]}]
        self.assertTrue(bind(bool_enum, {"b": True})["ok"])
        r = bind(bool_enum, {"b": 1})
        self.assertIn("TYPE_MISMATCH", error_codes(r))  # True != 1 semantics

        int_enum = [{"name": "n", "type": "integer", "enum": [1, 2, 3]}]
        self.assertTrue(bind(int_enum, {"n": 2})["ok"])
        r = bind(int_enum, {"n": True})
        self.assertIn("TYPE_MISMATCH", error_codes(r))
        self.assertEqual(error_codes(bind(int_enum, {"n": 4})), ["ENUM_MISMATCH"])

    def test_nullable_allows_null(self):
        params = [{"name": "n", "type": "integer", "nullable": True}]
        r = bind(params, {"n": None})
        self.assertTrue(r["ok"], r["errors"])
        self.assertIsNone(r["bound_args"]["n"])


class InjectionIsolationTest(unittest.TestCase):
    PARAMS = [
        {"name": "q", "type": "string", "required": True},
        {"name": "tenant", "type": "string", "injected": True},
        {"name": "scope", "type": "string", "injected": True, "context_key": "scope_name"},
        {"name": "maybe", "type": "string", "injected": True, "required": False},
    ]
    CTX = {"tenant": "t1", "scope_name": "s1", "maybe": "m"}

    def test_context_values_are_authoritative(self):
        r = bind(self.PARAMS, {"q": "x"}, self.CTX)
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["bound_args"]["tenant"], "t1")
        self.assertEqual(r["bound_args"]["scope"], "s1")
        self.assertEqual(r["bound_args"]["maybe"], "m")
        self.assertEqual(r["security_alerts"], [])

    def test_missing_required_injected_context(self):
        r = bind(self.PARAMS, {"q": "x"}, {"scope_name": "s"})
        self.assertFalse(r["ok"])
        self.assertIn(("MISSING_INJECTED_CONTEXT", "tenant"), error_pairs(r))

    def test_optional_injected_omitted_when_context_absent(self):
        r = bind(self.PARAMS, {"q": "x"}, {"tenant": "t", "scope_name": "s"})
        self.assertTrue(r["ok"], r["errors"])
        self.assertNotIn("maybe", r["bound_args"])

    def test_null_override_still_triggers_alert_under_reject(self):
        raw = {"q": "x", "tenant": None}
        r = bind(self.PARAMS, raw, self.CTX, "reject")
        self.assertFalse(r["ok"])
        self.assertIn("INJECTED_PARAM_OVERRIDE", error_codes(r))
        self.assertEqual(r["security_alerts"][0],
                         {"code": "INJECTED_PARAM_OVERRIDE", "param": "tenant", "policy": "reject"})

    def test_strip_drops_all_spoofed_keys_and_sorts_alerts(self):
        raw = {"q": "x", "tenant": "evil", "scope": "evil-scope"}
        r = bind(self.PARAMS, raw, self.CTX, "strip")
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["bound_args"]["tenant"], "t1")
        self.assertEqual(r["bound_args"]["scope"], "s1")
        self.assertEqual(r["security_alerts"], [
            {"code": "INJECTED_PARAM_OVERRIDE", "param": "scope", "policy": "strip"},
            {"code": "INJECTED_PARAM_OVERRIDE", "param": "tenant", "policy": "strip"},
        ])
        # The documented strip mutates the model raw_args by dropping spoofs.
        self.assertNotIn("tenant", raw)
        self.assertNotIn("scope", raw)
        # No spoofed value ever reaches the bound payload.
        self.assertNotIn("evil", json.dumps(r["bound_args"]))

    def test_present_injected_value_undergoes_type_validation(self):
        params = [{"name": "tenant", "type": "integer", "injected": True}]
        r = bind(params, {}, {"tenant": "not-an-int"})
        self.assertFalse(r["ok"])
        self.assertEqual(error_codes(r), ["TYPE_MISMATCH"])

    def test_invalid_policy_is_schema_error(self):
        report = evaluate_case({
            "operations": [{
                "op": "bind",
                "tool": make_tool([{"name": "q", "type": "string", "required": True}]),
                "raw_args": {"q": "x"},
                "injection_policy": "audit",
            }]
        })
        self.assertFalse(report["valid"])
        self.assertIn("injection_policy", report["error"])


class ExtraParamsTest(unittest.TestCase):
    def test_undeclared_param_rejected(self):
        params = [{"name": "q", "type": "string", "required": True}]
        r = bind(params, {"q": "x", "extra_flag": 1})
        self.assertFalse(r["ok"])
        self.assertEqual(error_pairs(r), [("UNKNOWN_PARAM", "extra_flag")])

    def test_allow_extra_copies_verbatim(self):
        params = [{"name": "q", "type": "string", "required": True}]
        nested = {"a": [1, 2]}
        r = bind(params, {"q": "x", "nested": nested}, allow_extra=True)
        self.assertTrue(r["ok"], r["errors"])
        self.assertIs(r["bound_args"]["nested"], nested)

    def test_allowed_extra_still_checked_for_nonfinite(self):
        params = [{"name": "q", "type": "string", "required": True}]
        r = bind(params, {"q": "x", "bad": math.nan}, allow_extra=True)
        self.assertFalse(r["ok"])
        self.assertEqual(error_pairs(r), [("NON_FINITE_NUMBER", "bad")])

    def test_multiple_unknown_params_all_reported_and_sorted(self):
        params = [{"name": "q", "type": "string"}]
        r = bind(params, {"zebra": 1, "alpha": 2})
        self.assertEqual(error_pairs(r), [
            ("UNKNOWN_PARAM", "alpha"), ("UNKNOWN_PARAM", "zebra"),
        ])


class NestedSchemaTest(unittest.TestCase):
    OBJECT_PARAM = [{
        "name": "obj", "type": "object", "required": True,
        "properties": {
            "token": {"type": "string", "required": True},
            "region": {"type": "string", "default": "ap-east"},
        },
    }]

    def test_nested_default_filled(self):
        r = bind(self.OBJECT_PARAM, {"obj": {"token": "tok"}})
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["bound_args"]["obj"], {"token": "tok", "region": "ap-east"})

    def test_nested_missing_required_has_dotted_path(self):
        r = bind(self.OBJECT_PARAM, {"obj": {}})
        self.assertEqual(error_pairs(r), [("MISSING_REQUIRED", "obj.token")])

    def test_nested_type_mismatch_has_dotted_path(self):
        params = [{
            "name": "obj", "type": "object", "required": True,
            "properties": {"count": {"type": "integer", "required": True}},
        }]
        r = bind(params, {"obj": {"count": "x"}})
        self.assertEqual(error_pairs(r), [("TYPE_MISMATCH", "obj.count")])

    def test_nested_undeclared_key_blocked(self):
        r = bind(self.OBJECT_PARAM, {"obj": {"token": "t", "bogus": 1}})
        self.assertEqual(error_pairs(r), [("UNKNOWN_PARAM", "obj.bogus")])

    def test_free_form_object_without_properties_accepted(self):
        params = [{"name": "obj", "type": "object", "required": True}]
        payload = {"anything": [1, {"deep": True}]}
        r = bind(params, {"obj": payload})
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["bound_args"]["obj"], payload)

    def test_nested_allow_extra_explicit(self):
        params = [{
            "name": "obj", "type": "object", "allow_extra": True,
            "properties": {"a": {"type": "string"}},
        }]
        r = bind(params, {"obj": {"a": "x", "z": 2}})
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["bound_args"]["obj"]["z"], 2)

    def test_nested_allow_extra_inherits_tool_policy(self):
        params = [{
            "name": "obj", "type": "object",
            "properties": {"a": {"type": "string"}},
        }]
        r = bind(params, {"obj": {"a": "x", "z": 2}}, allow_extra=True)
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["bound_args"]["obj"]["z"], 2)

    def test_allow_extra_inherits_through_array_items(self):
        params = [{
            "name": "rows", "type": "array",
            "items": {"type": "object", "properties": {"name": {"type": "string", "required": True}}},
        }]
        r = bind(params, {"rows": [{"name": "n", "meta": 1}]}, allow_extra=True)
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["bound_args"]["rows"][0]["meta"], 1)

    def test_array_items_validated_with_index_paths(self):
        params = [{"name": "tags", "type": "array", "items": {"type": "string"}}]
        r = bind(params, {"tags": ["a", 2, "c"]})
        self.assertEqual(error_pairs(r), [("TYPE_MISMATCH", "tags.1")])

    def test_array_items_nested_object_path(self):
        params = [{
            "name": "items", "type": "array",
            "items": {"type": "object", "properties": {"count": {"type": "integer"}}},
        }]
        r = bind(params, {"items": [{"count": 1}, {"count": "bad"}]})
        self.assertEqual(error_pairs(r), [("TYPE_MISMATCH", "items.1.count")])

    def test_nested_non_finite_recursive_paths(self):
        params = [{"name": "data", "type": "any", "required": True}]
        r = bind(params, {"data": {"a": [1, math.nan], "b": math.inf}})
        self.assertFalse(r["ok"])
        self.assertEqual(sorted(error_pairs(r)), [
            ("NON_FINITE_NUMBER", "data.a.1"),
            ("NON_FINITE_NUMBER", "data.b"),
        ])

    def test_mutable_defaults_are_deep_copied(self):
        params = [{"name": "tags", "type": "array", "default": ["a", "b"]}]
        first = bind(params, {})
        self.assertTrue(first["ok"], first["errors"])
        first["bound_args"]["tags"].append("mutated")
        second = bind(params, {})
        self.assertEqual(second["bound_args"]["tags"], ["a", "b"])

        nested_params = [{
            "name": "obj", "type": "object",
            "properties": {"tags": {"type": "array", "default": ["x"]}},
        }]
        first = bind(nested_params, {"obj": {}})
        first["bound_args"]["obj"]["tags"].append("y")
        second = bind(nested_params, {"obj": {}})
        self.assertEqual(second["bound_args"]["obj"]["tags"], ["x"])


class LimitsTest(unittest.TestCase):
    def test_depth_definition(self):
        self.assertEqual(measure_payload("x")[0], 0)
        self.assertEqual(measure_payload(1)[0], 0)
        self.assertEqual(measure_payload(True)[0], 0)
        self.assertEqual(measure_payload(None)[0], 0)
        self.assertEqual(measure_payload([])[0], 1)
        self.assertEqual(measure_payload({})[0], 1)
        self.assertEqual(measure_payload([[]])[0], 2)
        self.assertEqual(measure_payload({"a": []})[0], 2)
        self.assertEqual(measure_payload({"a": {"b": [1]}})[0], 3)
        self.assertEqual(measure_payload({"data": {"a": {"b": [1]}}})[0], 4)

    def test_utf8_byte_counting(self):
        depth, size = measure_payload({"text": "安全"})
        self.assertEqual(depth, 1)
        expected = len(json.dumps({"text": "安全"}, ensure_ascii=False,
                                  separators=(",", ":")).encode("utf-8"))
        self.assertEqual(size, expected)
        self.assertEqual(size, 17)  # 9 framing ASCII + 2*3 UTF-8 bytes

    def test_non_finite_makes_bytes_null(self):
        depth, size = measure_payload({"x": math.inf})
        self.assertEqual(depth, 1)
        self.assertIsNone(size)

    def test_depth_limit_boundary_inclusive(self):
        params = [{"name": "a", "type": "object"}]
        ok = bind(params, {}, max_depth=1)
        self.assertTrue(ok["ok"], ok["errors"])
        self.assertEqual(ok["metrics"]["depth"], 1)
        r = bind(params, {"a": {"b": 1}}, max_depth=1)
        self.assertEqual(error_codes(r), ["MAX_DEPTH_EXCEEDED"])
        self.assertEqual(r["metrics"]["depth"], 2)

    def test_bytes_limit_boundary_inclusive(self):
        raw = {"text": "ab"}  # compact encoding is exactly 13 UTF-8 bytes
        params = [{"name": "text", "type": "string", "required": True}]
        self.assertTrue(bind(params, raw, max_bytes=13)["ok"])
        r = bind(params, raw, max_bytes=12)
        self.assertEqual(error_codes(r), ["MAX_BYTES_EXCEEDED"])
        self.assertEqual(r["metrics"]["bytes"], 13)

    def test_bound_args_limits_checked_after_binding(self):
        # Raw input is shallow; server context supplies a deep value.
        params = [{"name": "ctx", "type": "object", "injected": True}]
        deep = {"a": {"b": {"c": 1}}}  # value depth 3 -> bound depth 4
        r = bind(params, {}, {"ctx": deep}, max_depth=2)
        self.assertFalse(r["ok"])
        self.assertIn("MAX_DEPTH_EXCEEDED", error_codes(r))


class RedactionTest(unittest.TestCase):
    def test_dotted_keep_last_basic(self):
        payload = {"credentials": {"token": "tok-live-9988"}}
        audit, paths = redact_payload(payload, [
            {"path": "credentials.token", "mode": "keep_last", "keep_last": 4, "mask": "***"},
        ])
        self.assertEqual(audit["credentials"]["token"], "***9988")
        self.assertEqual(paths, ["credentials.token"])
        # Source payload untouched.
        self.assertEqual(payload["credentials"]["token"], "tok-live-9988")

    def test_wildcard_over_list_with_null_and_short_secret(self):
        payload = {"headers": [
            {"authorization": "Bearer secret-4321"},
            {"authorization": "abcd"},
            {"authorization": None},
        ]}
        audit, paths = redact_payload(payload, [{"path": "headers.*.authorization"}])
        self.assertEqual(paths, ["headers.0.authorization", "headers.1.authorization"])
        self.assertEqual(audit["headers"][0]["authorization"], "***")
        self.assertEqual(audit["headers"][1]["authorization"], "***")
        self.assertIsNone(audit["headers"][2]["authorization"])
        self.assertEqual(payload["headers"][0]["authorization"], "Bearer secret-4321")

    def test_multiple_wildcards_and_tail_rules(self):
        payload = {"batches": [
            {"items": [{"secret": "s123456789"}, {"secret": "ab"}]},
            {"items": [{"secret": "zzzzzzzzzz"}]},
        ]}
        rules = [{"path": "batches.*.items.*.secret", "mode": "keep_last", "keep_last": 2}]
        audit, paths = redact_payload(payload, rules)
        self.assertEqual(paths, [
            "batches.0.items.0.secret",
            "batches.0.items.1.secret",
            "batches.1.items.0.secret",
        ])
        self.assertEqual(audit["batches"][0]["items"][0]["secret"], "***89")
        self.assertEqual(audit["batches"][0]["items"][1]["secret"], "***")  # len <= keep_last
        self.assertEqual(audit["batches"][1]["items"][0]["secret"], "***zz")

    def test_wildcard_over_dict_keys(self):
        payload = {"attrs": {"a": {"token": "abcdefgh"}, "b": {"token": "xy"}}}
        audit, paths = redact_payload(payload, [
            {"path": "attrs.*.token", "mode": "keep_last", "keep_last": 3},
        ])
        self.assertEqual(paths, ["attrs.a.token", "attrs.b.token"])
        self.assertEqual(audit["attrs"]["a"]["token"], "***fgh")
        self.assertEqual(audit["attrs"]["b"]["token"], "***")

    def test_later_rules_do_not_overwrite_concrete_path(self):
        payload = {"h": [{"auth": "secret-value"}]}
        first = [
            {"path": "h.*.auth", "mode": "mask", "mask": "FIRST"},
            {"path": "h.0.auth", "mode": "mask", "mask": "SECOND"},
        ]
        audit, paths = redact_payload(payload, first)
        self.assertEqual(audit["h"][0]["auth"], "FIRST")
        self.assertEqual(paths, ["h.0.auth"])

        second = [
            {"path": "h.0.auth", "mode": "mask", "mask": "CONCRETE"},
            {"path": "h.*.auth", "mode": "mask", "mask": "WILD"},
        ]
        audit2, paths2 = redact_payload(payload, second)
        self.assertEqual(audit2["h"][0]["auth"], "CONCRETE")
        self.assertEqual(paths2, ["h.0.auth"])

    def test_keep_last_zero_equal_length_and_non_string_all_mask(self):
        self.assertEqual(
            redact_payload({"a": "whatever"}, [{"path": "a", "mode": "keep_last", "keep_last": 0}])[0]["a"],
            "***",
        )
        self.assertEqual(
            redact_payload({"a": 12345}, [{"path": "a", "mode": "keep_last", "keep_last": 2}])[0]["a"],
            "***",
        )
        self.assertEqual(
            redact_payload({"a": "abcd"}, [{"path": "a", "mode": "keep_last", "keep_last": 4}])[0]["a"],
            "***",
        )
        self.assertEqual(
            redact_payload({"a": "abcde"}, [{"path": "a", "mode": "keep_last", "keep_last": 4, "mask": "##"}])[0]["a"],
            "##bcde",
        )

    def test_null_missing_and_type_mismatch_skipped_cleanly(self):
        audit, paths = redact_payload({"a": None}, ["a"])
        self.assertIsNone(audit["a"])
        self.assertEqual(paths, [])

        audit, paths = redact_payload({"a": {"b": 1}}, ["a.c.d"])
        self.assertEqual(audit, {"a": {"b": 1}})
        self.assertEqual(paths, [])

        audit, paths = redact_payload({"a": [1, 2]}, ["a.b"])
        self.assertEqual(audit, {"a": [1, 2]})
        self.assertEqual(paths, [])

        audit, paths = redact_payload({"a": [1, 2]}, ["a.5"])
        self.assertEqual(audit, {"a": [1, 2]})
        self.assertEqual(paths, [])

    def test_shorthand_strings_and_lexicographic_order(self):
        payload = {"z": "zsecret", "a": "asecret"}
        audit, paths = redact_payload(payload, ["z", {"path": "a", "mode": "mask"}])
        self.assertEqual(paths, ["a", "z"])
        self.assertEqual(audit["z"], "***")
        self.assertEqual(audit["a"], "***")

    def test_deep_copy_isolation_for_nested_payload(self):
        nested = {"k": {"v": "secret"}}
        audit, _ = redact_payload(nested, ["k.v"])
        audit["k"]["v"] = "changed"
        self.assertEqual(nested["k"]["v"], "secret")

    def test_redaction_through_bind_does_not_pollute_bound_args(self):
        tool = make_tool(
            [{"name": "secret", "type": "string"},
             {"name": "nested", "type": "object", "properties": {"token": {"type": "string"}}}],
            redact_paths=["secret", "nested.token"],
        )
        raw = {"secret": "top-secret", "nested": {"token": "tok-xyz"}}
        r = bind_tool_call(tool, raw)
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["audit_args"]["secret"], "***")
        self.assertEqual(r["audit_args"]["nested"]["token"], "***")
        self.assertEqual(r["bound_args"]["secret"], "top-secret")
        self.assertEqual(r["bound_args"]["nested"]["token"], "tok-xyz")
        # Input raw args are also untouched by redaction.
        self.assertEqual(raw["secret"], "top-secret")
        self.assertEqual(raw["nested"]["token"], "tok-xyz")

    def test_redact_payload_non_dict_passthrough(self):
        payload = ["a", "b"]
        result, paths = redact_payload(payload, ["0"])
        self.assertIs(result, payload)
        self.assertEqual(paths, [])


class SchemaValidationTest(unittest.TestCase):
    def assertInvalidCase(self, case):
        report = evaluate_case(case)
        self.assertFalse(report["valid"], f"expected invalid case: {case!r}")
        self.assertEqual(report["results"], [])
        self.assertTrue(report["error"])
        return report["error"]

    def bind_case(self, tool, raw_args=None, **op_kwargs):
        op = {"op": "bind", "tool": tool, "raw_args": {} if raw_args is None else raw_args}
        op.update(op_kwargs)
        return {"name": "invalid-case", "operations": [op]}

    def test_top_level_case_shape_errors(self):
        self.assertInvalidCase(None)
        self.assertInvalidCase("not-a-case")
        self.assertInvalidCase({"name": "x"})
        self.assertInvalidCase({"operations": []})
        self.assertInvalidCase({"operations": [{"op": "frobnicate"}]})
        self.assertInvalidCase({"operations": ["not-an-object"]})

    def test_tool_spec_errors(self):
        good_param = {"name": "q", "type": "string", "required": True}
        invalid_tools = [
            None,
            "tool",
            {"name": "", "params": []},
            {"name": 1, "params": []},
            {"name": "t", "params": {}},
            {"name": "t", "params": [{"type": "string"}]},
            {"name": "t", "params": [good_param, {"name": "q", "type": "string"}]},
            {"name": "t", "params": [{"name": "q", "type": "weird"}]},
            {"name": "t", "params": [{"name": "q", "type": "string", "required": "yes"}]},
            {"name": "t", "params": [{"name": "q", "type": "string", "nullable": 1}]},
            {"name": "t", "params": [{"name": "q", "type": "string", "enum": []}]},
            {"name": "t", "params": [{"name": "q", "type": "string", "enum": "x"}]},
            {"name": "t", "allow_extra": "yes", "params": []},
            {"name": "t", "max_depth": True, "params": []},
            {"name": "t", "max_depth": 0, "params": []},
            {"name": "t", "max_depth": -3, "params": []},
            {"name": "t", "max_depth": 1.5, "params": []},
            {"name": "t", "max_bytes": False, "params": []},
            {"name": "t", "max_bytes": 0, "params": []},
            {"name": "t", "max_bytes": "64", "params": []},
        ]
        for tool in invalid_tools:
            with self.subTest(tool=tool):
                self.assertInvalidCase(self.bind_case(tool))

    def test_injected_and_default_rules(self):
        self.assertInvalidCase(self.bind_case(
            {"name": "t", "params": [{"name": "tenant", "type": "string", "injected": True, "default": "x"}]}
        ))
        self.assertInvalidCase(self.bind_case(
            {"name": "t", "params": [{"name": "n", "type": "integer", "default": "not-int"}]}
        ))
        self.assertInvalidCase(self.bind_case(
            {"name": "t", "params": [{
                "name": "obj", "type": "object",
                "default": {},
                "properties": {"req": {"type": "string", "required": True}},
            }]}
        ))
        # context_key only allowed on injected params and must be non-empty.
        self.assertInvalidCase(self.bind_case(
            {"name": "t", "params": [{"name": "q", "type": "string", "context_key": "ctx"}]}
        ))
        self.assertInvalidCase(self.bind_case(
            {"name": "t", "params": [{"name": "tenant", "type": "string", "injected": True, "context_key": ""}]}
        ))

    def test_invalid_redact_rules(self):
        bad_rules = [
            [123],
            [{"mode": "mask"}],
            [{"path": "a..b"}],
            [{"path": ".a"}],
            [{"path": "a."}],
            [{"path": "a", "mode": "redact"}],
            [{"path": "a", "keep_last": -1}],
            [{"path": "a", "keep_last": True}],
            [{"path": "a", "mask": 123}],
            "not-a-list",
        ]
        for rules in bad_rules:
            with self.subTest(rules=rules):
                self.assertInvalidCase(self.bind_case(
                    {"name": "t", "params": [{"name": "q", "type": "string"}], "redact_paths": rules}
                ))

    def test_non_dict_inputs_and_policy(self):
        tool = {"name": "t", "params": [{"name": "q", "type": "string", "required": True}]}
        self.assertInvalidCase(self.bind_case(tool, raw_args=[1, 2]))
        self.assertInvalidCase(self.bind_case(tool, raw_args="nope"))
        self.assertInvalidCase(self.bind_case(tool, runtime_context=[1]))
        self.assertInvalidCase(self.bind_case(tool, raw_args={"q": "x"}, injection_policy="block"))

    def test_batch_schema_errors(self):
        self.assertInvalidCase({"operations": [{"op": "batch_bind", "tools": "x", "calls": []}]})
        self.assertInvalidCase({"operations": [{"op": "batch_bind", "tools": [
            {"name": "a", "params": []}, {"name": "a", "params": []}], "calls": []}]})
        self.assertInvalidCase({"operations": [{"op": "batch_bind", "tools": [
            {"name": "t", "params": [{"name": "q", "type": "string"}]}], "calls": "x"}]})
        self.assertInvalidCase({"operations": [{"op": "batch_bind", "tools": [
            {"name": "t", "params": [{"name": "q", "type": "string"}]}],
            "calls": [{"tool_name": "t", "raw_args": {"q": "x"}}]}]})  # missing call_id
        self.assertInvalidCase({"operations": [{"op": "batch_bind", "tools": [
            {"name": "t", "params": [{"name": "q", "type": "string"}]}],
            "calls": [{"call_id": "c", "tool_name": "t", "raw_args": []}]}]})

    def test_lenient_missing_type_defaults_to_any(self):
        report = evaluate_case(self.bind_case(
            {"name": "t", "params": [{"name": "q"}]}, raw_args={}
        ))
        self.assertTrue(report["valid"], report["error"])
        self.assertTrue(report["results"][0]["ok"], report["results"][0]["errors"])

    def test_bind_schema_error_is_value_error(self):
        with self.assertRaises(BindSchemaError):
            bind_tool_call({"name": "t", "params": [{"name": "q", "type": "bogus"}]}, {})
        self.assertTrue(issubclass(BindSchemaError, ValueError))


class BatchEdgeTest(unittest.TestCase):
    def test_one_unknown_tool_does_not_abort_batch(self):
        tools = [make_tool([{"name": "q", "type": "string", "required": True}], name="known")]
        case = {"operations": [{"op": "batch_bind", "tools": tools, "calls": [
            {"call_id": "c1", "tool_name": "ghost", "raw_args": {}},
            {"call_id": "c2", "tool_name": "known", "raw_args": {"q": "ok"}},
        ]}]}
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])
        batch = report["results"][0]
        self.assertEqual(batch["summary"], {"total": 2, "accepted": 1, "rejected": 1, "security_alerts": 0})
        self.assertEqual(error_codes(batch["calls"][0]), ["UNKNOWN_TOOL"])
        self.assertTrue(batch["calls"][1]["ok"])

    def test_batch_call_level_strip_policy(self):
        tools = [make_tool([
            {"name": "q", "type": "string", "required": True},
            {"name": "tenant", "type": "string", "injected": True},
        ], name="svc")]
        case = {"operations": [{"op": "batch_bind", "tools": tools, "calls": [
            {"call_id": "c1", "tool_name": "svc",
             "raw_args": {"q": "x", "tenant": "evil"},
             "runtime_context": {"tenant": "good"}, "injection_policy": "strip"},
        ]}]}
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])
        call = report["results"][0]["calls"][0]
        self.assertTrue(call["ok"], call["errors"])
        self.assertEqual(call["bound_args"]["tenant"], "good")
        self.assertEqual(call["security_alerts"][0]["policy"], "strip")


class CliTest(unittest.TestCase):
    def _run_cli(self, fixture):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "funcbind_check.py"), str(FIXTURES / fixture)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )

    def test_basic_cli_emits_strict_json_and_exits_zero(self):
        proc = self._run_cli("basic_bind.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertIsInstance(reports, list)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["results"][0]["audit_args"]["api_key"], "***")

    def test_strict_cli_completes_with_findings_and_no_nan_leak(self):
        proc = self._run_cli("strict_bind.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("NaN", proc.stdout)
        self.assertNotIn("Infinity", proc.stdout)
        reports = json.loads(proc.stdout)
        self.assertTrue(reports[0]["valid"])
        codes = []
        for result in reports[0]["results"]:
            codes.extend(e["code"] for e in result.get("errors", []))
            for call in result.get("calls", []) if result.get("op") == "batch_bind" else []:
                codes.extend(e["code"] for e in call["errors"])
        for expected in ("INJECTED_PARAM_OVERRIDE", "UNKNOWN_PARAM", "NON_FINITE_NUMBER",
                         "TYPE_MISMATCH", "MAX_DEPTH_EXCEEDED", "MAX_BYTES_EXCEEDED", "UNKNOWN_TOOL"):
            self.assertIn(expected, codes)

    def test_cli_without_arguments_returns_usage_code(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "funcbind_check.py")],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()

