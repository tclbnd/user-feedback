import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from openapiro import CaseError, evaluate_case
from openapiro.engine import (
    build_description,
    match_route,
    parse_accept,
    pick_media,
    serialize,
    split_query,
)
from openapiro_check import build_reports, main

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
EVIDENCE = Path(__file__).resolve().parent.parent / "evidence"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_routing(self):
        reqs = {r["id"]: r for r in load("basic_openapiro.json")["requests"]}
        self.assertEqual(reqs["r1"]["operation"], "listPets")
        self.assertEqual(reqs["r1"]["params"], {"query.limit": 10, "query.tags": ["cat", "dog"]})
        self.assertEqual(reqs["r7"]["params"], {"path.storeId": "s1", "path.petId": 7})
        self.assertEqual([reqs[k]["error"] for k in ("r4", "r5", "r6")], ["NOT_FOUND", "METHOD_NOT_ALLOWED", "PARAM_INVALID"])

    def test_media_type(self):
        reqs = {r["id"]: r for r in load("basic_openapiro.json")["requests"]}
        self.assertEqual(reqs["r2"]["media_type"], "application/xml")
        self.assertEqual(reqs["r3"]["media_type"], "application/json")
        self.assertEqual(reqs["r8"]["error"], "NOT_ACCEPTABLE")

    def test_serialize(self):
        out = [s["result"] for s in load("basic_openapiro.json")["serialized"]]
        self.assertEqual(out, ["3,4,5", "tags=cat&tags=dog", "limit=20", "true"])

    def test_paths_required(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "paths": {}, "requests": []})


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.paths = build_description({
            "name": "routing",
            "paths": {
                "/orders/latest": {"get": {"operationId": "latest"}},
                "/orders/{orderId}": {
                    "get": {"operationId": "one", "parameters": [
                        {"name": "orderId", "in": "path", "required": True,
                         "schema": {"type": "integer"}}]}},
                "/{scope}/orders/{orderId}": {
                    "get": {"operationId": "scoped", "parameters": [
                        {"name": "scope", "in": "path", "required": True},
                        {"name": "orderId", "in": "path", "required": True,
                         "schema": {"type": "integer"}}]}},
                "/regions/{region}/orders/{period}": {
                    "get": {"operationId": "regions", "parameters": [
                        {"name": "region", "in": "path", "required": True},
                        {"name": "period", "in": "path", "required": True}]}},
            },
            "requests": [],
        })

    def test_literal_segment_wins_over_variable(self):
        status, template, _, _ = match_route(self.paths, "/orders/latest")
        self.assertEqual(status, "ok")
        self.assertEqual(template, "/orders/latest")

    def test_variable_route_still_matches_other_values(self):
        status, template, _, captures = match_route(self.paths, "/orders/42")
        self.assertEqual(status, "ok")
        self.assertEqual(template, "/orders/{orderId}")
        self.assertEqual(captures, {"orderId": "42"})

    def test_more_literal_segments_win(self):
        status, template, _, _ = match_route(self.paths, "/regions/eu/orders/2026")
        self.assertEqual(status, "ok")
        self.assertEqual(template, "/regions/{region}/orders/{period}")

    def test_same_shape_templates_rejected_at_load(self):
        with self.assertRaises(CaseError):
            build_description({
                "name": "amb",
                "paths": {
                    "/{a}/x": {"get": {"parameters": [
                        {"name": "a", "in": "path", "required": True}]}},
                    "/{b}/x": {"get": {"parameters": [
                        {"name": "b", "in": "path", "required": True}]}},
                },
                "requests": [],
            })

    def test_distinct_shapes_with_equal_literal_count_are_ambiguous(self):
        report = evaluate_case({
            "name": "tie",
            "paths": {
                "/{a}/x": {"get": {"parameters": [
                    {"name": "a", "in": "path", "required": True}]}},
                "/y/{b}": {"get": {"parameters": [
                    {"name": "b", "in": "path", "required": True}]}},
            },
            "requests": [{"id": "a", "method": "GET", "path": "/y/x"}],
        })
        self.assertEqual(report["requests"][0]["error"], "AMBIGUOUS_PATH")
        self.assertIsNone(report["requests"][0]["template"])

    def test_not_found(self):
        status, template, _, _ = match_route(self.paths, "/nope/9/8")
        self.assertEqual(status, "not_found")
        self.assertIsNone(template)


class GatewayReplayTest(unittest.TestCase):
    def setUp(self):
        self.reqs = {r["id"]: r for r in load("gateway_openapiro.json")["requests"]}
        self.ser = {s["id"]: s for s in load("gateway_openapiro.json")["serialized"]}

    def test_literal_route_and_accept_fallback(self):
        req = self.reqs["g1"]
        self.assertEqual(req["operation"], "latestOrder")
        self.assertEqual(req["response"], "200")
        self.assertEqual(req["media_type"], "application/json")

    def test_path_item_parameters_are_merged(self):
        req = self.reqs["g2"]
        self.assertEqual(req["operation"], "getOrder")
        self.assertEqual(req["params"], {"path.orderId": 17, "header.X-Tenant": "acme"})
        self.assertEqual(req["media_type"], "application/xml")

    def test_inherited_required_header_missing(self):
        req = self.reqs["g3"]
        self.assertEqual(req["error"], "PARAM_MISSING")
        self.assertEqual(req["param"], "header.X-Tenant")
        self.assertEqual(req["operation"], "DELETE /orders/{orderId}")
        self.assertIsNone(req["params"])

    def test_scoped_route_and_empty_response_content(self):
        req = self.reqs["g4"]
        self.assertEqual(req["operation"], "scopedOrder")
        self.assertEqual(req["params"], {"path.orderId": 17, "path.scope": "orders"})
        self.assertIsNone(req["response"])
        self.assertIsNone(req["media_type"])

    def test_matrix_object_path_parameter(self):
        req = self.reqs["g5"]
        self.assertEqual(req["params"], {
            "path.region": "eu-west",
            "path.period": {"from": 20260101, "to": 20260131},
        })
        self.assertEqual(req["media_type"], "application/json")

    def test_pipe_deep_object_and_plus_decoding(self):
        req = self.reqs["g6"]
        self.assertIsNone(req["error"])
        self.assertEqual(req["params"]["query.ids"], [3, 5, 8])
        self.assertEqual(req["params"]["query.fields"], ["id", "total"])
        self.assertEqual(req["params"]["query.filter"], {"paid": True, "min": 9.5})
        self.assertEqual(req["params"]["query.q"], "gift+card,2026")
        self.assertEqual(req["response"], "2XX")
        self.assertEqual(req["media_type"], "text/csv")

    def test_pipe_array_with_bad_integer(self):
        req = self.reqs["g7"]
        self.assertEqual(req["error"], "PARAM_INVALID")
        self.assertEqual(req["param"], "query.ids")

    def test_q_zero_excludes_media_type(self):
        self.assertEqual(self.reqs["g8"]["error"], "NOT_ACCEPTABLE")

    def test_serialized_fragments(self):
        self.assertEqual(self.ser["e1"]["result"], ";from=20260101;to=20260131")
        self.assertEqual(self.ser["e2"]["result"], "ids=3|5|8")
        self.assertEqual(self.ser["e3"]["result"], "filter[paid]=true&filter[min]=9.5")
        self.assertEqual(self.ser["e4"]["result"], "fields=id,total")
        self.assertEqual(self.ser["e5"]["result"], ".gift%20card.a%2Fb")
        self.assertEqual(self.ser["e6"]["result"], "q=gift%20card%2C2026")

    def test_form_style_on_header_is_invalid(self):
        self.assertEqual(self.ser["e7"]["error"], "STYLE_INVALID")
        self.assertIsNone(self.ser["e7"]["result"])


class QueryDecodingTest(unittest.TestCase):
    def test_percent_decoded_but_plus_is_literal(self):
        values, brackets = split_query("q=gift+card%2C2026&f%5Ba%5D=1")
        self.assertEqual(values, {"q": ["gift+card,2026"]})
        self.assertEqual(brackets, {"f": {"a": ["1"]}})

    def test_deep_object_brackets_collected_per_key(self):
        values, brackets = split_query("filter[paid]=true&filter[min]=9.5")
        self.assertEqual(values, {})
        self.assertEqual(brackets, {"filter": {"paid": ["true"], "min": ["9.5"]}})


class AcceptNegotiationTest(unittest.TestCase):
    DECLARED = ["application/json", "text/csv", "application/xml"]

    def test_missing_accept_uses_first_declared(self):
        self.assertEqual(pick_media(None, self.DECLARED), "application/json")
        self.assertEqual(pick_media("", self.DECLARED), "application/json")

    def test_wildcard_and_q_values(self):
        self.assertEqual(pick_media("application/*;q=0.5, */*;q=0.1", self.DECLARED),
                         "application/json")

    def test_specificity_beats_q_but_q_orders_remaining(self):
        self.assertEqual(pick_media("text/*;q=0.9, application/json;q=0.6, application/xml",
                                    self.DECLARED), "application/xml")

    def test_q_zero_rejects_type(self):
        self.assertEqual(pick_media("application/json;q=0, image/*", self.DECLARED),
                         "NOT_ACCEPTABLE")

    def test_case_insensitive_comparison(self):
        self.assertEqual(pick_media("APPLICATION/XML", self.DECLARED), "application/xml")

    def test_no_valid_ranges_falls_back_to_first_declared(self):
        self.assertEqual(pick_media("not-a-range, , text/plain;q=bad", self.DECLARED),
                         "application/json")

    def test_empty_declared_types(self):
        self.assertIsNone(pick_media("application/json", []))

    def test_parse_accept_ranges(self):
        ranges = parse_accept("text/csv;q=0.8, application/json;q=0.4")
        self.assertEqual(ranges, [("text", "csv", 0.8), ("application", "json", 0.4)])


class ResponseSelectionTest(unittest.TestCase):
    def _run(self, responses):
        report = evaluate_case({
            "name": "resp",
            "paths": {"/r": {"get": {"responses": responses}}},
            "requests": [{"id": "a", "method": "GET", "path": "/r"}],
        })
        return report["requests"][0]

    def test_smallest_two_xx_numeric_key(self):
        req = self._run({"204": {"content": {"application/json": {}}},
                         "200": {"content": {"text/csv": {}}}})
        self.assertEqual(req["response"], "200")
        self.assertEqual(req["media_type"], "text/csv")

    def test_two_xx_family_then_default(self):
        self.assertEqual(self._run({"2XX": {}})["response"], "2XX")
        self.assertEqual(self._run({"default": {}})["response"], "default")
        self.assertIsNone(self._run({"400": {}})["response"])

    def test_no_content_means_null_media_type(self):
        self.assertIsNone(self._run({"204": {}})["media_type"])


class ParameterStyleParsingTest(unittest.TestCase):
    def _eval(self, parameter, path=None, query="", headers=None):
        path_param = {"name": "id", "in": "path", "required": True,
                      "schema": {"type": "string"}}
        payload = {
            "name": "styles",
            "paths": {"/r/{id}": {"get": {"parameters": [path_param, parameter],
                                          "responses": {"200": {}}}}},
            "requests": [{"id": "a", "method": "GET",
                          "path": (path or "/r/x") + ("?" + query if query else ""),
                          "headers": headers or {}}],
        }
        return evaluate_case(payload)["requests"][0]

    def test_label_array_exploded(self):
        req = self._eval(
            {"name": "id", "in": "path", "style": "label", "explode": True, "required": True,
             "schema": {"type": "array", "items": {"type": "string"}}},
            path="/r/.a.b")
        self.assertEqual(req["params"], {"path.id": ["a", "b"]})

    def test_simple_object_non_exploded(self):
        req = self._eval(
            {"name": "id", "in": "path", "required": True,
             "schema": {"type": "object", "properties": {"k": {"type": "string"}}}},
            path="/r/k,v")
        self.assertEqual(req["params"], {"path.id": {"k": "v"}})

    def test_space_delimited_query(self):
        req = self._eval(
            {"name": "ids", "in": "query", "style": "spaceDelimited", "explode": False,
             "schema": {"type": "array", "items": {"type": "integer"}}},
            path="/r/x", query="ids=1%202%203")
        self.assertEqual(req["params"], {"path.id": "x", "query.ids": [1, 2, 3]})

    def test_form_object_exploded_from_bracket_free_pairs(self):
        req = self._eval(
            {"name": "f", "in": "query",
             "schema": {"type": "object", "properties": {"a": {"type": "integer"},
                                                        "b": {"type": "boolean"}}}},
            path="/r/x", query="a=7&b=true")
        self.assertEqual(req["params"], {"path.id": "x",
                                         "query.f": {"a": 7, "b": True}})

    def test_header_simple_array(self):
        req = self._eval(
            {"name": "X-List", "in": "header",
             "schema": {"type": "array", "items": {"type": "string"}}},
            headers={"X-List": "one,two"})
        self.assertEqual(req["params"], {"path.id": "x",
                                         "header.X-List": ["one", "two"]})

    def test_missing_required_query(self):
        req = self._eval({"name": "q", "in": "query", "required": True}, path="/r/x")
        self.assertEqual(req["error"], "PARAM_MISSING")
        self.assertEqual(req["param"], "query.q")

    def test_boolean_is_strict(self):
        req = self._eval(
            {"name": "flag", "in": "query", "schema": {"type": "boolean"}},
            path="/r/x", query="flag=yes")
        self.assertEqual(req["error"], "PARAM_INVALID")
        self.assertEqual(req["param"], "query.flag")


class SerializerTest(unittest.TestCase):
    def s(self, entry):
        return serialize({"id": "x", **entry})

    def test_style_defaults(self):
        self.assertEqual(self.s({"name": "q", "in": "query", "value": "a b"})["result"], "q=a%20b")
        self.assertEqual(self.s({"name": "id", "in": "path", "value": "a/b"})["result"], "a%2Fb")
        self.assertEqual(self.s({"name": "X-F", "in": "header", "value": True})["result"], "true")

    def test_label_and_matrix_variants(self):
        self.assertEqual(self.s({"name": "id", "in": "path", "style": "label",
                                 "explode": False, "value": ["a", "b"]})["result"], ".a,b")
        self.assertEqual(self.s({"name": "id", "in": "path", "style": "matrix",
                                 "value": 5})["result"], ";id=5")
        self.assertEqual(self.s({"name": "id", "in": "path", "style": "matrix",
                                 "explode": True, "value": [1, 2]})["result"], ";id=1;id=2")

    def test_form_object_variants(self):
        value = {"a": 1, "b": 2}
        self.assertEqual(self.s({"name": "f", "in": "query", "value": value})["result"],
                         "a=1&b=2")
        self.assertEqual(self.s({"name": "f", "in": "query", "explode": False,
                                 "value": value})["result"], "f=a,1,b,2")

    def test_space_and_pipe_carry_name_prefix(self):
        self.assertEqual(self.s({"name": "ids", "in": "query", "style": "spaceDelimited",
                                 "explode": False, "value": [1, 2]})["result"], "ids=1%202")
        self.assertEqual(self.s({"name": "ids", "in": "query", "style": "pipeDelimited",
                                 "explode": False, "value": [1, 2]})["result"], "ids=1|2")

    def test_invalid_style_location(self):
        self.assertEqual(self.s({"name": "id", "in": "header", "style": "form",
                                 "value": "x"})["error"], "STYLE_INVALID")
        self.assertEqual(self.s({"name": "ids", "in": "query", "style": "pipeDelimited",
                                 "explode": True, "value": [1]})["error"], "STYLE_INVALID")
        self.assertEqual(self.s({"name": "f", "in": "query", "style": "deepObject",
                                 "explode": False, "value": {"a": 1}})["error"], "STYLE_INVALID")

    def test_value_errors(self):
        self.assertEqual(self.s({"name": "ids", "in": "query", "style": "pipeDelimited",
                                 "explode": False, "value": "nope"})["error"], "VALUE_INVALID")
        self.assertEqual(self.s({"name": "ids", "in": "path",
                                 "value": [1, None]})["error"], "VALUE_INVALID")
        self.assertEqual(self.s({"name": "ids", "in": "path",
                                 "value": [[1]]})["error"], "VALUE_INVALID")
        self.assertEqual(self.s({"name": "q", "in": "query", "value": None})["error"],
                         "VALUE_INVALID")

    def test_non_string_keys_are_encoded(self):
        self.assertEqual(self.s({"name": "f", "in": "query", "style": "deepObject",
                                 "explode": True, "value": {"a b": 1}})["result"],
                         "f[a%20b]=1")


class DescriptionValidationTest(unittest.TestCase):
    def base(self, paths):
        return {"name": "v", "paths": paths, "requests": []}

    def test_same_shape_templates_rejected(self):
        with self.assertRaises(CaseError):
            build_description(self.base({
                "/{a}": {"get": {"parameters": [
                    {"name": "a", "in": "path", "required": True}]}},
                "/{b}": {"get": {"parameters": [
                    {"name": "b", "in": "path", "required": True}]}},
            }))

    def test_template_variable_must_match_required_path_params(self):
        with self.assertRaises(CaseError):
            build_description(self.base({
                "/r/{id}": {"get": {"parameters": [
                    {"name": "other", "in": "path", "required": True}]}}}))

    def test_unknown_style_for_location_rejected(self):
        with self.assertRaises(CaseError):
            build_description(self.base({
                "/r": {"get": {"parameters": [
                    {"name": "h", "in": "header", "style": "label"}]}}}))

    def test_duplicate_request_id_rejected(self):
        with self.assertRaises(CaseError):
            build_description({
                "name": "v",
                "paths": {"/r": {"get": {}}},
                "requests": [{"id": "a", "method": "GET", "path": "/r"},
                             {"id": "a", "method": "GET", "path": "/r"}],
            })

    def test_param_error_ordering_path_query_header_then_codepoint(self):
        report = evaluate_case({
            "name": "order",
            "paths": {"/r/{id}": {"get": {"parameters": [
                {"name": "b", "in": "query", "required": True},
                {"name": "id", "in": "path", "required": True,
                 "schema": {"type": "integer"}},
                {"name": "a", "in": "query", "required": True},
            ]}}},
            "requests": [{"id": "x", "method": "GET", "path": "/r/notint?a=1"}],
        })
        req = report["requests"][0]
        self.assertEqual(req["error"], "PARAM_INVALID")
        self.assertEqual(req["param"], "path.id")


class CliTest(unittest.TestCase):
    def test_build_reports_marks_invalid_file(self):
        reports, failed = build_reports([str(FIXTURES / "basic_openapiro.json"),
                                         str(FIXTURES / "missing.json")])
        self.assertTrue(failed)
        self.assertTrue(reports[0]["valid"])
        self.assertFalse(reports[1]["valid"])
        self.assertIsNone(reports[1]["requests"])

    def test_main_writes_evidence_file_and_returns_zero(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "evidence.json"
            with redirect_stdout(out):
                code = main([str(FIXTURES / "basic_openapiro.json"), "-o", str(evidence)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(evidence.read_text(encoding="utf-8")),
                             json.loads(out.getvalue()))

    def test_main_returns_one_for_invalid_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"name": "x", "paths": {}, "requests": []}),
                           encoding="utf-8")
            self.assertEqual(main([str(bad)]), 1)


class EvidenceTest(unittest.TestCase):
    CASES = ("basic_openapiro", "gateway_openapiro")

    def test_committed_evidence_matches_fresh_report(self):
        for stem in self.CASES:
            with self.subTest(stem=stem):
                payload = json.loads((FIXTURES / (stem + ".json")).read_text(encoding="utf-8"))
                fresh = json.dumps(
                    [{"file": stem + ".json", **evaluate_case(payload)}],
                    ensure_ascii=False, indent=2) + "\n"
                stored = (EVIDENCE / (stem + ".report.json")).read_text(encoding="utf-8")
                self.assertEqual(fresh, stored)


if __name__ == "__main__":
    unittest.main()
