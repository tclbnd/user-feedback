import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from iampolicy import PolicyError, evaluate_case, glob_match

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
VERSION = "2012-10-17"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def evaluate(layers, requests, name="unit-case"):
    return evaluate_case({"name": name, "layers": layers, "requests": requests})


def identity_layer(*statements):
    return [{"Version": VERSION, "Statement": list(statements)}]


def request(rid="r1", action="s3:GetObject", resource="arn:aws:s3:::bucket/object", context=None):
    req = {"id": rid, "action": action, "resource": resource}
    if context is not None:
        req["context"] = context
    return req


def allow(action="s3:GetObject", resource="arn:aws:s3:::bucket/*", sid=None, condition=None,
          action_key="Action", resource_key="Resource"):
    st = {"Effect": "Allow", action_key: action, resource_key: resource}
    if sid is not None:
        st["Sid"] = sid
    if condition is not None:
        st["Condition"] = condition
    return st


def deny(action="s3:*", resource="*", sid=None, condition=None,
         action_key="Action", resource_key="Resource"):
    st = {"Effect": "Deny", action_key: action, resource_key: resource}
    if sid is not None:
        st["Sid"] = sid
    if condition is not None:
        st["Condition"] = condition
    return st


def one_decision(statement, context=None, **req_kwargs):
    """Evaluate a single identity policy with one statement and one request."""
    req = request(context=context, **req_kwargs)
    report = evaluate({"identity": identity_layer(statement)}, [req])
    return report["decisions"][0]


def expect_policy_error(testcase, payload):
    with testcase.assertRaises(PolicyError):
        evaluate_case(payload)


class BasicEvaluationTest(unittest.TestCase):
    def test_identity_allow_and_deny(self):
        rep = load("basic_iampolicy.json")
        self.assertEqual([d["decision"] for d in rep["decisions"]], ["Allow", "ExplicitDeny", "ImplicitDeny", "Allow"])
        self.assertEqual(rep["decisions"][1]["matched"], [{"layer": "identity", "policy": 0, "statement": 1, "sid": "NoSecrets"}])
        self.assertEqual(rep["decisions"][2]["missing"], ["identity"])

    def test_identity_summary(self):
        rep = load("basic_iampolicy.json")
        self.assertEqual(rep["summary"], {"Allow": 2, "ExplicitDeny": 1, "ImplicitDeny": 1})
        self.assertEqual([m["layer"] for m in rep["decisions"][0]["matched"]], ["identity"])

    def test_version_is_required(self):
        with self.assertRaises(PolicyError):
            evaluate_case({"name": "t", "layers": {"identity": [{"Statement": []}]},
                           "requests": [{"id": "a", "action": "s3:GetObject", "resource": "x"}]})


class StrictFixtureMultiLayerTest(unittest.TestCase):
    """The shipped strict fixture exercises SCP + boundary + identity together."""

    @classmethod
    def setUpClass(cls):
        cls.report = load("strict_iampolicy.json")
        cls.by_id = {d["id"]: d for d in cls.report["decisions"]}

    def test_decision_sequence(self):
        self.assertEqual(
            [d["decision"] for d in self.report["decisions"]],
            ["Allow", "Allow", "ImplicitDeny", "ExplicitDeny",
             "Allow", "ImplicitDeny", "ImplicitDeny"],
        )
        self.assertEqual([d["id"] for d in self.report["decisions"]],
                         ["s1", "s2", "s3", "s4", "s5", "s6", "s7"])

    def test_office_ip_allows_both_ipv4_and_ipv6(self):
        expected = [
            {"layer": "scp", "policy": 0, "statement": 0, "sid": "FullAccess"},
            {"layer": "boundary", "policy": 0, "statement": 0, "sid": "Ceiling"},
            {"layer": "identity", "policy": 0, "statement": 0, "sid": "DataFromOffice"},
        ]
        self.assertEqual(self.by_id["s1"]["decision"], "Allow")
        self.assertEqual(self.by_id["s1"]["matched"], expected)
        self.assertEqual(self.by_id["s1"]["missing"], [])
        self.assertEqual(self.by_id["s2"]["matched"], expected)

    def test_out_of_range_ip_is_implicit_deny_missing_identity(self):
        d = self.by_id["s3"]
        self.assertEqual(d["decision"], "ImplicitDeny")
        self.assertEqual(d["matched"], [])
        self.assertEqual(d["missing"], ["identity"])

    def test_eu_scp_notaction_deny_is_explicit_with_full_attribution(self):
        d = self.by_id["s4"]
        self.assertEqual(d["decision"], "ExplicitDeny")
        self.assertEqual(d["missing"], [])
        self.assertEqual(d["matched"], [
            {"layer": "scp", "policy": 0, "statement": 1, "sid": "EuRegionGuard"},
        ])

    def test_allow_attributes_every_layer_in_canonical_order(self):
        d = self.by_id["s5"]
        self.assertEqual(d["decision"], "Allow")
        self.assertEqual(d["matched"], [
            {"layer": "scp", "policy": 0, "statement": 0, "sid": "FullAccess"},
            {"layer": "boundary", "policy": 0, "statement": 0, "sid": "Ceiling"},
            {"layer": "identity", "policy": 1, "statement": 0, "sid": None},
        ])

    def test_boundary_gap_blocks_putitem_and_ec2(self):
        self.assertEqual(self.by_id["s6"]["decision"], "ImplicitDeny")
        self.assertEqual(self.by_id["s6"]["missing"], ["boundary"])
        self.assertEqual(self.by_id["s6"]["matched"], [])
        self.assertEqual(self.by_id["s7"]["decision"], "ImplicitDeny")
        self.assertEqual(self.by_id["s7"]["missing"], ["boundary"])

    def test_summary(self):
        self.assertEqual(
            self.report["summary"],
            {"Allow": 3, "ExplicitDeny": 1, "ImplicitDeny": 3},
        )
        self.assertTrue(self.report["valid"])
        self.assertIsNone(self.report["error"])


class LayerIntersectionTest(unittest.TestCase):
    def test_three_enabled_layers_intersect_and_sort_attribution(self):
        # Deliberately pass layers in non-canonical key order.
        layers = {
            "identity": identity_layer(allow(sid="IdAllow", resource="*")),
            "scp": [{"Version": VERSION, "Statement": allow(sid="ScpAllow", resource="*")}],
            "boundary": [{"Version": VERSION, "Statement": allow(sid="BoundAllow", resource="*")}],
        }
        report = evaluate(layers, [request(resource="*")])
        d = report["decisions"][0]
        self.assertEqual(d["decision"], "Allow")
        self.assertEqual([(m["layer"], m["sid"]) for m in d["matched"]],
                         [("scp", "ScpAllow"), ("boundary", "BoundAllow"), ("identity", "IdAllow")])

    def test_empty_enabled_layer_participates_in_intersection(self):
        layers = {
            "scp": [],
            "boundary": [{"Version": VERSION, "Statement": allow(resource="*")}],
            "identity": identity_layer(allow(resource="*")),
        }
        d = evaluate(layers, [request(resource="*")])["decisions"][0]
        self.assertEqual(d["decision"], "ImplicitDeny")
        self.assertEqual(d["matched"], [])
        self.assertEqual(d["missing"], ["scp"])

    def test_null_and_absent_optional_layers_are_disabled(self):
        layers = {
            "scp": None,
            "boundary": [{"Version": VERSION, "Statement": allow(sid="B", resource="*")}],
            "identity": identity_layer(allow(sid="I", resource="*")),
        }
        d = evaluate(layers, [request(resource="*")])["decisions"][0]
        self.assertEqual(d["decision"], "Allow")
        self.assertEqual([m["layer"] for m in d["matched"]], ["boundary", "identity"])

        layers_no_scp = {
            "boundary": [{"Version": VERSION, "Statement": allow(sid="B", resource="*")}],
            "identity": identity_layer(allow(sid="I", resource="*")),
        }
        d2 = evaluate(layers_no_scp, [request(resource="*")])["decisions"][0]
        self.assertEqual(d2["decision"], "Allow")
        self.assertEqual([m["layer"] for m in d2["matched"]], ["boundary", "identity"])

    def test_missing_layers_listed_in_canonical_order(self):
        layers = {
            "scp": [{"Version": VERSION, "Statement": allow(action="*", resource="*", sid="ScpAll")}],
            "boundary": [],
            "identity": identity_layer(allow(action="s3:GetObject", resource="*")),
        }
        d = evaluate(layers, [request(action="ec2:DescribeInstances", resource="*")])["decisions"][0]
        self.assertEqual(d["decision"], "ImplicitDeny")
        self.assertEqual(d["missing"], ["boundary", "identity"])

    def test_explicit_deny_in_any_layer_wins_and_all_denies_attributed(self):
        layers = {
            "scp": [{
                "Version": VERSION,
                "Statement": [
                    allow(action="*", resource="*", sid="ScpFull"),
                    deny(action="s3:*", resource="*", sid="ScpDeny"),
                ],
            }],
            "boundary": [{
                "Version": VERSION,
                "Statement": deny(action="s3:GetObject", resource="*", sid="BoundDeny"),
            }],
            "identity": identity_layer(allow(action="s3:GetObject", resource="*", sid="IdAllow")),
        }
        d = evaluate(layers, [request(resource="*")])["decisions"][0]
        self.assertEqual(d["decision"], "ExplicitDeny")
        self.assertEqual(d["missing"], [])
        # All hitting deny statements, sorted by layer/policy/statement; the
        # matching Allow statements are not part of ExplicitDeny attribution.
        self.assertEqual(d["matched"], [
            {"layer": "scp", "policy": 0, "statement": 1, "sid": "ScpDeny"},
            {"layer": "boundary", "policy": 0, "statement": 0, "sid": "BoundDeny"},
        ])

    def test_deny_in_identity_layer_blocks_layer_intersection(self):
        layers = {
            "scp": [{"Version": VERSION, "Statement": allow(action="*", resource="*")}],
            "boundary": [{"Version": VERSION, "Statement": allow(action="*", resource="*")}],
            "identity": identity_layer(
                allow(action="*", resource="*"),
                deny(action="s3:DeleteObject", resource="arn:aws:s3:::b/*", sid="NoDelete"),
            ),
        }
        d = evaluate(layers, [request(action="s3:DeleteObject",
                                     resource="arn:aws:s3:::b/x")])["decisions"][0]
        self.assertEqual(d["decision"], "ExplicitDeny")
        self.assertEqual(d["matched"], [
            {"layer": "identity", "policy": 0, "statement": 1, "sid": "NoDelete"},
        ])

    def test_unknown_layer_and_missing_identity_rejected(self):
        base_policy = {"Version": VERSION, "Statement": [allow()]}
        expect_policy_error(self, {"name": "t",
                                   "layers": {"identity": [base_policy], "unknown": []},
                                   "requests": [request()]})
        expect_policy_error(self, {"name": "t", "layers": {"scp": []},
                                   "requests": [request()]})
        expect_policy_error(self, {"name": "t", "layers": {"identity": None},
                                   "requests": [request()]})
        expect_policy_error(self, {"name": "t", "layers": {"identity": "not-a-list"},
                                   "requests": [request()]})


class NotActionNotResourceTest(unittest.TestCase):
    def test_notaction_is_inverse_action_set(self):
        stmts = [
            deny(action=["iam:*", "sts:*"], action_key="NotAction",
                 resource="*", sid="DenyExceptIamSts"),
            allow(action="iam:*", resource="*", sid="IamAllow"),
        ]
        report = evaluate(
            {"identity": identity_layer(*stmts)},
            [request(rid="s3", action="s3:GetObject", resource="*"),
             request(rid="iam", action="iam:CreateUser", resource="*")],
        )
        by_id = {d["id"]: d for d in report["decisions"]}
        self.assertEqual(by_id["s3"]["decision"], "ExplicitDeny")
        self.assertEqual(by_id["s3"]["matched"], [
            {"layer": "identity", "policy": 0, "statement": 0, "sid": "DenyExceptIamSts"},
        ])
        self.assertEqual(by_id["iam"]["decision"], "Allow")
        self.assertEqual(by_id["iam"]["matched"], [
            {"layer": "identity", "policy": 0, "statement": 1, "sid": "IamAllow"},
        ])

    def test_notresource_is_inverse_resource_set(self):
        st = allow(action="s3:GetObject",
                   resource=["arn:aws:s3:::public/*"], resource_key="NotResource",
                   sid="PrivateOnly")
        report = evaluate(
            {"identity": identity_layer(st)},
            [request(rid="private", resource="arn:aws:s3:::private/data.csv"),
             request(rid="public", resource="arn:aws:s3:::public/data.csv")],
        )
        by_id = {d["id"]: d for d in report["decisions"]}
        self.assertEqual(by_id["private"]["decision"], "Allow")
        self.assertEqual(by_id["private"]["matched"][0]["sid"], "PrivateOnly")
        self.assertEqual(by_id["public"]["decision"], "ImplicitDeny")
        self.assertEqual(by_id["public"]["missing"], ["identity"])

    def test_exactly_one_action_and_resource_element_required(self):
        good = {"Version": VERSION, "Statement": [allow()]}
        base = {"name": "t", "layers": {"identity": [good]}, "requests": [request()]}

        def with_statement(mutate):
            policy = json.loads(json.dumps(good))
            mutate(policy["Statement"][0])
            payload = json.loads(json.dumps(base))
            payload["layers"]["identity"] = [policy]
            expect_policy_error(self, payload)

        with_statement(lambda s: s.update({"NotAction": "s3:*"}))
        with_statement(lambda s: s.pop("Action"))
        with_statement(lambda s: s.update({"NotResource": "*"}))
        with_statement(lambda s: s.pop("Resource"))


class ConditionOperatorTest(unittest.TestCase):
    def _decision(self, condition, context=None, action="s3:GetObject",
                  resource="arn:aws:s3:::bucket/object"):
        return one_decision(
            allow(action=action, resource=resource, condition=condition),
            context=context, action=action, resource=resource,
        )

    def test_string_equals_case_sensitive_values_case_insensitive_keys(self):
        d = self._decision({"StringEquals": {"Env": "prod"}}, {"env": "prod"})
        self.assertEqual(d["decision"], "Allow")
        d = self._decision({"StringEquals": {"Env": "prod"}}, {"env": "Prod"})
        self.assertEqual(d["decision"], "ImplicitDeny")

    def test_string_like_wildcards(self):
        d = self._decision({"StringLike": {"aws:RequestedRegion": "eu-*"}},
                           {"aws:RequestedRegion": "eu-west-1"})
        self.assertEqual(d["decision"], "Allow")
        d = self._decision({"StringLike": {"aws:RequestedRegion": "eu-*"}},
                           {"aws:RequestedRegion": "us-east-1"})
        self.assertEqual(d["decision"], "ImplicitDeny")
        d = self._decision({"StringLike": {"k": "a?c"}}, {"k": "abc"})
        self.assertEqual(d["decision"], "Allow")
        d = self._decision({"StringLike": {"k": "a?c"}}, {"k": "ac"})
        self.assertEqual(d["decision"], "ImplicitDeny")

    def test_arn_like_matches_arn_wildcards(self):
        d = self._decision(
            {"ArnLike": {"aws:ResourceArn": "arn:aws:s3:::bucket/*"}},
            {"aws:ResourceArn": "arn:aws:s3:::bucket/path/to/object"},
        )
        self.assertEqual(d["decision"], "Allow")
        d = self._decision(
            {"ArnLike": {"aws:ResourceArn": "arn:aws:s3:::bucket/*"}},
            {"aws:ResourceArn": "arn:aws:s3:::other/object"},
        )
        self.assertEqual(d["decision"], "ImplicitDeny")

    def test_ip_address_v4_v6_cidr_and_host_bits(self):
        cond = {"IpAddress": {"aws:SourceIp": ["10.0.0.0/8", "2001:db8::/32"]}}
        self.assertEqual(self._decision(cond, {"aws:SourceIp": "10.1.2.3"})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"aws:SourceIp": "2001:db8::5"})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"aws:SourceIp": "192.168.1.1"})["decision"], "ImplicitDeny")
        # Host bits of a CIDR condition value are ignored.
        self.assertEqual(
            self._decision({"IpAddress": {"aws:SourceIp": "10.0.0.5/8"}},
                            {"aws:SourceIp": "10.9.9.9"})["decision"],
            "Allow",
        )
        self.assertEqual(
            self._decision({"IpAddress": {"aws:SourceIp": "203.0.113.1"}},
                            {"aws:SourceIp": "203.0.113.1"})["decision"],
            "Allow",
        )

    def test_ip_address_invalid_value_rejected(self):
        expect_policy_error(self, {
            "name": "t",
            "layers": {"identity": identity_layer(allow(
                condition={"IpAddress": {"aws:SourceIp": "not-an-ip"}}))},
            "requests": [request(context={"aws:SourceIp": "1.2.3.4"})],
        })

    def test_bool_operator_accepts_strings_and_booleans(self):
        self.assertEqual(self._decision({"Bool": {"k": "true"}}, {"k": "true"})["decision"], "Allow")
        self.assertEqual(self._decision({"Bool": {"k": "true"}}, {"k": "false"})["decision"], "ImplicitDeny")
        self.assertEqual(self._decision({"Bool": {"k": True}}, {"k": "true"})["decision"], "Allow")
        self.assertEqual(
            self._decision({"Bool": {"k": ["true", "false"]}}, {"k": "false"})["decision"],
            "Allow",
        )
        expect_policy_error(self, {
            "name": "t",
            "layers": {"identity": identity_layer(allow(condition={"Bool": {"k": "yes"}}))},
            "requests": [request(context={"k": "true"})],
        })

    def test_numeric_less_than(self):
        cond = {"NumericLessThan": {"aws:MultiFactorAuthAge": "3600"}}
        self.assertEqual(self._decision(cond, {"aws:MultiFactorAuthAge": "1200"})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"aws:MultiFactorAuthAge": "3600"})["decision"], "ImplicitDeny")
        self.assertEqual(self._decision(cond, {"aws:MultiFactorAuthAge": "9999"})["decision"], "ImplicitDeny")
        self.assertEqual(
            self._decision({"NumericLessThan": {"k": 100}}, {"k": "50"})["decision"], "Allow")
        self.assertEqual(
            self._decision({"NumericLessThan": {"k": 1.5}}, {"k": "1.4"})["decision"], "Allow")
        expect_policy_error(self, {
            "name": "t",
            "layers": {"identity": identity_layer(allow(
                condition={"NumericLessThan": {"k": "not-a-number"}}))},
            "requests": [request(context={"k": "1"})],
        })

    def test_if_exists_suffix(self):
        cond = {"StringEqualsIfExists": {"k": "v"}}
        self.assertEqual(self._decision(cond, {})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"k": "v"})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"k": "other"})["decision"], "ImplicitDeny")
        # Without IfExists a missing key fails the condition.
        self.assertEqual(
            self._decision({"StringEquals": {"k": "v"}}, {})["decision"], "ImplicitDeny")

    def test_unknown_operator_rejected(self):
        expect_policy_error(self, {
            "name": "t",
            "layers": {"identity": identity_layer(allow(
                condition={"StringEqualsIgnoreCase": {"k": "v"}}))},
            "requests": [request()],
        })

    def test_multivalued_default_matches_any_request_value(self):
        cond = {"StringEquals": {"k": "b"}}
        self.assertEqual(self._decision(cond, {"k": ["a", "b"]})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"k": ["a", "c"]})["decision"], "ImplicitDeny")

    def test_multiple_condition_values_are_or(self):
        self.assertEqual(
            self._decision({"StringEquals": {"k": ["a", "b"]}}, {"k": "b"})["decision"],
            "Allow",
        )

    def test_for_any_value_prefix(self):
        cond = {"ForAnyValue:StringEquals": {"k": ["x", "y"]}}
        self.assertEqual(self._decision(cond, {"k": ["z", "y"]})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"k": ["z", "w"]})["decision"], "ImplicitDeny")

    def test_for_all_values_requires_every_request_value_to_match(self):
        cond = {"ForAllValues:StringEquals": {"aws:TagKeys": ["env", "team", "ops"]}}
        self.assertEqual(
            self._decision(cond, {"aws:TagKeys": ["env", "team"]})["decision"], "Allow")
        self.assertEqual(
            self._decision(cond, {"aws:TagKeys": ["env", "team", "cost"]})["decision"],
            "ImplicitDeny",
        )
        # AWS set-operator quirk: an empty request value set satisfies ForAllValues.
        self.assertEqual(
            self._decision(cond, {"aws:TagKeys": []})["decision"], "Allow")

    def test_for_all_values_with_if_exists_combination(self):
        cond = {"ForAllValues:StringEqualsIfExists": {"k": ["a"]}}
        self.assertEqual(self._decision(cond, {})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"k": ["a"]})["decision"], "Allow")
        self.assertEqual(self._decision(cond, {"k": ["b"]})["decision"], "ImplicitDeny")

    def test_duplicate_case_insensitive_context_keys_rejected(self):
        expect_policy_error(self, {
            "name": "t",
            "layers": {"identity": identity_layer(allow())},
            "requests": [request(context={"K": "a", "k": "b"})],
        })

    def test_condition_entries_are_anded(self):
        cond = {
            "StringEquals": {"env": "prod"},
            "IpAddress": {"aws:SourceIp": "10.0.0.0/8"},
        }
        self.assertEqual(
            self._decision(cond, {"env": "prod", "aws:SourceIp": "10.1.1.1"})["decision"],
            "Allow",
        )
        self.assertEqual(
            self._decision(cond, {"env": "prod", "aws:SourceIp": "192.168.0.1"})["decision"],
            "ImplicitDeny",
        )
        self.assertEqual(
            self._decision(cond, {"env": "dev", "aws:SourceIp": "10.1.1.1"})["decision"],
            "ImplicitDeny",
        )

    def test_empty_condition_value_list_rejected(self):
        expect_policy_error(self, {
            "name": "t",
            "layers": {"identity": identity_layer(allow(
                condition={"StringEquals": {"k": []}}))},
            "requests": [request()],
        })


class AttributionShapeAndSummaryTest(unittest.TestCase):
    def test_all_hitting_allows_listed_in_index_order(self):
        layers = {
            "scp": [{
                "Version": VERSION,
                "Statement": [
                    allow(action="*", resource="*", sid="ScpStar"),
                    allow(action="s3:*", resource="*", sid="ScpS3"),
                ],
            }],
            "boundary": [{
                "Version": VERSION,
                "Statement": allow(action="s3:GetObject", resource="*", sid="Bound"),
            }],
            "identity": [
                {"Version": VERSION, "Statement": [allow(sid="Id0", resource="*")]},
                {"Version": VERSION, "Statement": [allow(sid=None, resource="*")]},
            ],
        }
        report = evaluate(layers, [request(resource="*")])
        d = report["decisions"][0]
        self.assertEqual(d["decision"], "Allow")
        self.assertEqual(d["matched"], [
            {"layer": "scp", "policy": 0, "statement": 0, "sid": "ScpStar"},
            {"layer": "scp", "policy": 0, "statement": 1, "sid": "ScpS3"},
            {"layer": "boundary", "policy": 0, "statement": 0, "sid": "Bound"},
            {"layer": "identity", "policy": 0, "statement": 0, "sid": "Id0"},
            {"layer": "identity", "policy": 1, "statement": 0, "sid": None},
        ])

    def test_report_and_entry_shape(self):
        report = load("basic_iampolicy.json")
        self.assertEqual(set(report.keys()), {"name", "valid", "error", "decisions", "summary"})
        for d in report["decisions"]:
            self.assertEqual(set(d.keys()), {"id", "decision", "matched", "missing"})
            self.assertIn(d["decision"], ("Allow", "ExplicitDeny", "ImplicitDeny"))
            for m in d["matched"]:
                self.assertEqual(set(m.keys()), {"layer", "policy", "statement", "sid"})
                self.assertIsInstance(m["policy"], int)
                self.assertIsInstance(m["statement"], int)

    def test_summary_counts_each_decision(self):
        layers = {"identity": identity_layer(
            allow(action="s3:GetObject", resource="arn:aws:s3:::b/*"),
            deny(action="s3:DeleteObject", resource="arn:aws:s3:::b/*"),
        )}
        reqs = [
            request(rid="a", action="s3:GetObject", resource="arn:aws:s3:::b/o"),
            request(rid="b", action="s3:DeleteObject", resource="arn:aws:s3:::b/o"),
            request(rid="c", action="s3:PutObject", resource="arn:aws:s3:::b/o"),
        ]
        report = evaluate(layers, reqs)
        self.assertEqual(report["summary"],
                         {"Allow": 1, "ExplicitDeny": 1, "ImplicitDeny": 1})
        self.assertEqual([d["id"] for d in report["decisions"]], ["a", "b", "c"])


class InputValidationTest(unittest.TestCase):
    def _valid_payload(self):
        return {
            "name": "valid",
            "layers": {"identity": [{"Version": VERSION, "Statement": [allow()]}]},
            "requests": [request()],
        }

    def test_top_level_schema(self):
        expect_policy_error(self, [])
        expect_policy_error(self, {"layers": {}, "requests": [request()]})
        expect_policy_error(self, {"name": "", "layers": {}, "requests": [request()]})
        expect_policy_error(self, {"name": "t", "layers": {}, "requests": []})
        expect_policy_error(self, {"name": "t", "layers": {}, "requests": None})

    def test_request_schema_and_unique_ids(self):
        payload = self._valid_payload()
        payload["requests"] = [
            request(rid="dup"),
            request(rid="dup", action="s3:ListBucket", resource="arn:aws:s3:::b"),
        ]
        expect_policy_error(self, payload)

        for bad_request in [
            {"action": "s3:GetObject", "resource": "x"},  # missing id
            {"id": "", "action": "s3:GetObject", "resource": "x"},
            {"id": "r", "action": "GetObject", "resource": "x"},
            {"id": "r", "action": "s3:Get*", "resource": "x"},
            {"id": "r", "action": "s3:", "resource": "x"},
            {"id": "r", "action": "s3:GetObject", "resource": ""},
            {"id": "r", "action": "s3:GetObject", "resource": "x", "context": {"k": 1}},
            {"id": "r", "action": "s3:GetObject", "resource": "x", "context": {"k": [1]}},
            "not-an-object",
        ]:
            payload = self._valid_payload()
            payload["requests"] = [bad_request]
            expect_policy_error(self, payload)

    def test_policy_and_statement_schema(self):
        bad_policies = [
            {"Statement": [allow()]},  # missing Version
            {"Version": "2011-06-15", "Statement": [allow()]},
            {"Version": VERSION, "Statement": []},
            {"Version": VERSION, "Statement": "nope"},
            {"Version": VERSION, "Statement": [{"Effect": "Maybe", "Action": "a", "Resource": "r"}]},
            {"Version": VERSION, "Statement": [{"Action": "a", "Resource": "r"}]},
            {"Version": VERSION, "Statement": [{"Effect": "Allow", "Action": "", "Resource": "r"}]},
            {"Version": VERSION, "Statement": [{"Effect": "Allow", "Action": ["a", ""], "Resource": "r"}]},
            {"Version": VERSION, "Statement": [{"Effect": "Allow", "Action": "a", "Resource": ["r", 1]}]},
            {"Version": VERSION, "Statement": [allow(sid=7)]},
        ]
        for policy in bad_policies:
            payload = self._valid_payload()
            payload["layers"]["identity"] = [policy]
            expect_policy_error(self, payload)

    def test_glob_match_helper(self):
        self.assertTrue(glob_match("s3:*", "s3:GetObject"))
        self.assertTrue(glob_match("a?c", "axc"))
        self.assertFalse(glob_match("a?c", "ac"))
        # Resource globbing is case-sensitive at the call site; the helper itself
        # is a plain whole-string matcher.
        self.assertFalse(glob_match("ARN", "arn"))


class CliTest(unittest.TestCase):
    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "iampolicy_check.py", *args],
            cwd=str(ROOT), capture_output=True, text=True,
        )

    def test_cli_strict_fixture_success(self):
        proc = self._run_cli(str(FIXTURES / "strict_iampolicy.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["file"], "strict_iampolicy.json")
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        self.assertEqual(len(report["decisions"]), 7)
        self.assertEqual(report["summary"],
                         {"Allow": 3, "ExplicitDeny": 1, "ImplicitDeny": 3})

    def test_cli_missing_file_reports_invalid_and_keeps_order(self):
        missing = str(FIXTURES / "does_not_exist.json")
        proc = self._run_cli(str(FIXTURES / "basic_iampolicy.json"), missing)
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["file"] for r in reports],
                         ["basic_iampolicy.json", "does_not_exist.json"])
        self.assertTrue(reports[0]["valid"])
        self.assertFalse(reports[1]["valid"])
        self.assertIsNotNone(reports[1]["error"])
        self.assertIsNone(reports[1]["decisions"])
        self.assertIsNone(reports[1]["summary"])

    def test_cli_no_arguments_exits_usage_code(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr)

    def test_cli_malformed_json_and_schema_error_exit_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "bad_json.json"
            bad_json.write_text("{ not valid json", encoding="utf-8")
            bad_schema = Path(tmp) / "bad_schema.json"
            bad_schema.write_text(json.dumps({
                "name": "broken",
                "layers": {"identity": [{"Version": "2012-10-17", "Statement": []}]},
                "requests": [request()],
            }), encoding="utf-8")
            proc = self._run_cli(str(bad_json), str(bad_schema))
            self.assertEqual(proc.returncode, 1)
            reports = json.loads(proc.stdout)
            self.assertEqual([r["name"] for r in reports], [Path(bad_json).stem, "broken"])
            self.assertTrue(all(not r["valid"] and r["error"] for r in reports))
            self.assertTrue(all(r["decisions"] is None and r["summary"] is None for r in reports))


if __name__ == "__main__":
    unittest.main()
