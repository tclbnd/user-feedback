"""Unit tests for the batchctl packer, reconciler, workflow, and case runner."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from batchctl import BatchError, evaluate_case, pack_batch, reconcile_results, run_workflow, validate_record
from batchctl.packer import DEFAULT_ALLOWED_URLS

ROOT = Path(__file__).resolve().parent.parent


def chat_line(custom_id, content="hello", **body_overrides):
    body = {"model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": content}]}
    body.update(body_overrides)
    return json.dumps({"custom_id": custom_id, "method": "POST",
                       "url": "/v1/chat/completions", "body": body},
                      ensure_ascii=False, separators=(",", ":"))


def embed_line(custom_id, value="text"):
    return json.dumps({"custom_id": custom_id, "method": "POST",
                       "url": "/v1/embeddings",
                       "body": {"model": "text-embedding-3-small", "input": value}},
                      separators=(",", ":"))


def receipt(custom_id, status_code=200, body=None):
    return json.dumps({"custom_id": custom_id,
                       "response": {"status_code": status_code,
                                    "body": body if body is not None else {}}},
                      separators=(",", ":"))


class BasicBatchCtlTest(unittest.TestCase):
    def test_basic_pack(self):
        case = json.loads((ROOT / "fixtures/basic_batch.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0, r1 = report["results"][0], report["results"][1]
        self.assertEqual(r0["status"], "ok")
        self.assertEqual(r0["summary"]["shard_count"], 1)
        self.assertEqual(r0["summary"]["packed_records"], 2)
        self.assertEqual(r1["summary"]["packed_records"], 2)

    def test_basic_reconcile(self):
        case = json.loads((ROOT / "fixtures/basic_batch.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertEqual([x["custom_id"] for x in r2["ordered_records"]], ["req-1", "req-2"])
        self.assertEqual(r2["summary"]["succeeded"], 2)
        self.assertEqual(r2["summary"]["usage"]["total_tokens"], 35)


class ValidateRecordTest(unittest.TestCase):
    def _err(self, line, urls=DEFAULT_ALLOWED_URLS):
        obj, error = validate_record(line, 1, urls)
        self.assertIsNone(obj)
        return error["code"]

    def test_json_and_object_errors(self):
        self.assertEqual(self._err("{not-json"), "invalid_json")
        self.assertEqual(self._err("[1, 2]"), "not_object")
        self.assertEqual(self._err("123"), "not_object")

    def test_custom_id_rules(self):
        empty_id = '{"custom_id":"","method":"POST","url":"/v1/embeddings","body":{"model":"m","input":"x"}}'
        self.assertEqual(self._err(empty_id), "invalid_custom_id")
        self.assertEqual(self._err('{"custom_id":"has space","method":"POST","url":"/v1/embeddings","body":{"model":"m","input":"x"}}'),
                         "invalid_custom_id")
        self.assertEqual(self._err('{"custom_id":"café","method":"POST","url":"/v1/embeddings","body":{"model":"m","input":"x"}}'),
                         "invalid_custom_id")
        self.assertEqual(self._err('{"custom_id":"' + "a" * 65 + '","method":"POST","url":"/v1/embeddings","body":{"model":"m","input":"x"}}'),
                         "invalid_custom_id")
        obj, error = validate_record(embed_line("a" * 64, "x"), 1)
        self.assertIsNone(error)
        self.assertEqual(obj["custom_id"], "a" * 64)

    def test_method_rules(self):
        self.assertEqual(self._err(embed_line("m", "x").replace('"POST"', '"post"')),
                         "invalid_method")
        self.assertEqual(self._err(embed_line("m", "x").replace('"method":"POST",', '')),
                         "invalid_method")

    def test_url_rules(self):
        self.assertEqual(self._err(embed_line("u", "x").replace("/v1/embeddings", "/v1/audio")),
                         "disallowed_url")
        obj, error = validate_record(embed_line("u", "x"), 1, allowed_urls=["/v1/embeddings"])
        self.assertIsNone(error)

    def test_body_model_rules(self):
        whitespace_model = json.dumps({
            "custom_id": "b", "method": "POST", "url": "/v1/chat/completions",
            "body": {"model": "   ", "messages": [{"role": "user", "content": "x"}]}})
        self.assertEqual(self._err(whitespace_model), "invalid_body")
        non_dict_body = json.dumps({
            "custom_id": "b", "method": "POST", "url": "/v1/chat/completions",
            "body": "oops"})
        self.assertEqual(self._err(non_dict_body), "invalid_body")

    def test_chat_endpoint_body_rules(self):
        self.assertEqual(self._err(chat_line("c", messages=[])), "invalid_endpoint_body")
        self.assertEqual(self._err(chat_line("c", messages="nope")), "invalid_endpoint_body")
        self.assertEqual(self._err(chat_line("c", messages=[{"role": "wizard", "content": "hi"}])),
                         "invalid_endpoint_body")
        self.assertEqual(self._err(chat_line("c", messages=[{"role": "user", "content": 7}])),
                         "invalid_endpoint_body")
        # null content only allowed for assistant with non-empty tool_calls
        self.assertEqual(self._err(chat_line("c", messages=[{"role": "user", "content": None}])),
                         "invalid_endpoint_body")
        self.assertEqual(self._err(chat_line(
            "c", messages=[{"role": "assistant", "content": None, "tool_calls": []}])),
            "invalid_endpoint_body")
        obj, error = validate_record(chat_line(
            "c", messages=[{"role": "assistant", "content": None,
                           "tool_calls": [{"id": "t1"}]}]), 1)
        self.assertIsNone(error)
        # list content is acceptable
        obj, error = validate_record(chat_line(
            "c", messages=[{"role": "user", "content": [{"type": "text", "text": "hi"}]}]), 1)
        self.assertIsNone(error)
        self.assertEqual(self._err(chat_line("c", max_tokens=0)), "invalid_endpoint_body")
        self.assertEqual(self._err(chat_line("c", max_tokens=True)), "invalid_endpoint_body")
        obj, error = validate_record(chat_line("c", max_tokens=None), 1)
        self.assertIsNone(error)

    def test_embeddings_endpoint_body_rules(self):
        self.assertEqual(self._err(embed_line("e", "")), "invalid_endpoint_body")
        self.assertEqual(self._err(embed_line("e", ["a", ""])), "invalid_endpoint_body")
        self.assertEqual(self._err(embed_line("e", 123)), "invalid_endpoint_body")
        self.assertEqual(self._err(embed_line("e", [1, "two"])), "invalid_endpoint_body")
        self.assertEqual(self._err(embed_line("e", [1, True])), "invalid_endpoint_body")
        for valid in ("plain", ["a", "b"], [1, 2, 3]):
            obj, error = validate_record(embed_line("e", valid), 1)
            self.assertIsNone(error, valid)


class PackBatchTest(unittest.TestCase):
    def test_strict_failure_contract(self):
        report = pack_batch([embed_line("ok", "x"), "{bad", chat_line("c", messages=[])])
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["shards"], [])
        self.assertEqual(report["quarantined"], [])
        self.assertEqual([e["code"] for e in report["errors"]],
                         ["invalid_json", "invalid_endpoint_body"])
        self.assertEqual(report["summary"]["packed_records"], 0)
        self.assertEqual(report["summary"]["shard_count"], 0)
        self.assertEqual(report["summary"]["total_bytes"], 0)
        self.assertEqual(report["summary"]["total_lines"], 3)
        self.assertEqual(report["summary"]["valid_records"], 1)
        self.assertEqual(report["summary"]["error_count"], 2)

    def test_quarantine_continues_packing(self):
        report = pack_batch([embed_line("good", "x"), "{bad", embed_line("good2", "y")],
                            mode="quarantine")
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["errors"], [])
        self.assertEqual(len(report["quarantined"]), 1)
        self.assertEqual(report["quarantined"][0]["code"], "invalid_json")
        self.assertEqual(report["summary"]["packed_records"], 2)
        self.assertEqual(report["summary"]["error_count"], 1)

        clean = pack_batch([embed_line("good", "x")], mode="quarantine")
        self.assertEqual(clean["status"], "ok")

    def test_duplicate_custom_id_modes(self):
        lines = [embed_line("dup", "a"), embed_line("dup", "b")]
        strict = pack_batch(lines)
        self.assertEqual(strict["status"], "failed")
        self.assertEqual(strict["errors"][0]["code"], "duplicate_custom_id")
        quar = pack_batch(lines, mode="quarantine")
        self.assertEqual(quar["status"], "partial")
        self.assertEqual(quar["quarantined"][0]["code"], "duplicate_custom_id")
        self.assertEqual(quar["summary"]["valid_records"], 1)
        self.assertEqual(quar["shards"][0]["custom_ids"], ["dup"])

    def test_duplicate_detected_even_when_first_completed(self):
        report = pack_batch(
            [embed_line("x", "a"), embed_line("y", "b"), embed_line("x", "c")],
            mode="quarantine", completed_ids=["x"])
        self.assertEqual(report["skipped_completed_ids"], ["x"])
        self.assertEqual(report["quarantined"][0]["code"], "duplicate_custom_id")
        self.assertEqual(report["shards"][0]["custom_ids"], ["y"])

    def test_blank_interior_line_is_invalid_json(self):
        report = pack_batch(embed_line("a", "x") + "\n\n" + embed_line("b", "y"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual([e["line"] for e in report["errors"]], [2])
        self.assertEqual(report["errors"][0]["code"], "invalid_json")

    def test_utf8_byte_boundary_sharding(self):
        line = chat_line("cn", "中文分片字节边界测试")
        record = json.dumps(json.loads(line), ensure_ascii=False,
                            separators=(",", ":")) + "\n"
        size = len(record.encode("utf-8"))
        # one record fits, two together do not -> sequential split by UTF-8 bytes
        cap = size + 1
        self.assertLess(size, cap)
        self.assertGreater(size * 2, cap)
        report = pack_batch([line, line.replace("cn", "cn2")], max_shard_bytes=cap)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(report["shards"]), 2)
        for shard in report["shards"]:
            self.assertEqual(shard["request_count"], 1)
            self.assertEqual(shard["byte_size"], len(shard["jsonl"].encode("utf-8")))
            self.assertLessEqual(shard["byte_size"], cap)
        self.assertEqual(sum(s["byte_size"] for s in report["shards"]),
                         report["summary"]["total_bytes"])

    def test_byte_size_counts_newline_and_utf8_bytes(self):
        report = pack_batch([chat_line("cn", "漢字")])
        shard = report["shards"][0]
        self.assertTrue(shard["jsonl"].endswith("\n"))
        self.assertEqual(shard["byte_size"], len(shard["jsonl"].encode("utf-8")))
        self.assertEqual(report["summary"]["total_bytes"], shard["byte_size"])
        # canonical serialization: compact separators, unescaped non-ASCII
        self.assertIn("漢字", shard["jsonl"])
        self.assertNotIn(", ", shard["jsonl"])
        self.assertNotIn(": ", shard["jsonl"])

    def test_record_exceeding_byte_cap_is_never_truncated(self):
        big = embed_line("big", "x" * 400)
        strict = pack_batch([big, embed_line("small", "ok")], max_shard_bytes=120)
        self.assertEqual(strict["status"], "failed")
        self.assertEqual(strict["errors"][0]["code"], "record_exceeds_max_bytes")
        quar = pack_batch([big, embed_line("small", "ok")],
                          mode="quarantine", max_shard_bytes=120)
        self.assertEqual(quar["status"], "partial")
        self.assertEqual(quar["quarantined"][0]["code"], "record_exceeds_max_bytes")
        self.assertEqual(quar["shards"][0]["custom_ids"], ["small"])

    def test_request_count_shard_limit(self):
        lines = [embed_line("k-%d" % i, "t") for i in range(5)]
        report = pack_batch(lines, max_requests_per_shard=2, max_shard_bytes=4096)
        self.assertEqual([s["request_count"] for s in report["shards"]], [2, 2, 1])
        self.assertEqual([s["shard_index"] for s in report["shards"]], [0, 1, 2])
        # every shard stays within both limits
        for shard in report["shards"]:
            self.assertLessEqual(shard["request_count"], 2)
            self.assertLessEqual(shard["byte_size"], 4096)

    def test_completed_ids_resume_and_byte_cap_exemption(self):
        big = embed_line("done", "x" * 300)
        lines = [big, embed_line("todo", "y")]
        report = pack_batch(lines, max_shard_bytes=120, completed_ids=["done", "ghost"])
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["skipped_completed_ids"], ["done"])
        self.assertEqual(report["summary"]["skipped_completed"], 1)
        self.assertEqual(report["shards"][0]["custom_ids"], ["todo"])
        self.assertEqual(report["summary"]["packed_records"], 1)
        self.assertEqual(report["summary"]["valid_records"], 2)

    def test_config_validation_raises(self):
        with self.assertRaises(BatchError):
            pack_batch([], mode="lenient")
        with self.assertRaises(BatchError):
            pack_batch([], max_shard_bytes=0)
        with self.assertRaises(BatchError):
            pack_batch([], max_shard_bytes=True)
        with self.assertRaises(BatchError):
            pack_batch([], max_requests_per_shard=False)
        with self.assertRaises(BatchError):
            pack_batch([], allowed_urls=[])
        with self.assertRaises(BatchError):
            pack_batch([], allowed_urls=["no-leading-slash"])
        with self.assertRaises(BatchError):
            pack_batch([], completed_ids="nope")
        with self.assertRaises(BatchError):
            pack_batch([1, 2])


class ReconcileResultsTest(unittest.TestCase):
    def test_ordering_usage_and_missing_total_fallback(self):
        files = [
            receipt("b", 200, {"usage": {"prompt_tokens": 3, "completion_tokens": 4}})
            + "\n" + receipt("a", 200, {"usage": {"prompt_tokens": 5}}),
        ]
        report = reconcile_results(["a", "b", "c"], files)
        self.assertEqual([r["custom_id"] for r in report["ordered_records"]],
                         ["a", "b", "c"])
        a, b, c = report["ordered_records"]
        self.assertEqual(a["status"], "succeeded")
        self.assertEqual(a["usage"], {"prompt_tokens": 5, "completion_tokens": 0,
                                      "total_tokens": 5})
        self.assertEqual(b["usage"]["total_tokens"], 7)
        self.assertEqual(c["status"], "missing")
        self.assertEqual(list(c.keys()), ["custom_id", "status", "status_code",
                                          "error_code", "usage"])
        self.assertEqual(report["missing_ids"], ["c"])
        self.assertEqual(report["retry_ids"], ["c"])
        self.assertEqual(report["summary"]["usage"],
                         {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12})

    def test_malformed_lines(self):
        content = "\n".join([
            "{broken",
            "[1,2]",
            json.dumps({"response": {"status_code": 200}}),
            json.dumps({"custom_id": "", "response": {"status_code": 200}}),
            json.dumps({"custom_id": 9, "response": {"status_code": 200}}),
            json.dumps({"custom_id": "x", "response": {"status_code": "200"}}),
            json.dumps({"custom_id": "y", "response": {"status_code": True}}),
            receipt("good", 200),
        ])
        report = reconcile_results(["good"], [content])
        self.assertEqual(report["summary"]["malformed_lines"], 7)
        sources = {(m["source"], m["file_index"], m["line"]) for m in report["malformed_lines"]}
        self.assertIn(("response", 0, 1), sources)
        self.assertEqual(report["summary"]["succeeded"], 1)

    def test_orphans_and_duplicates_first_wins(self):
        responses = [
            receipt("x", 200) + "\n" + receipt("orphan", 200),
            receipt("x", 500, {"error": {"code": "boom"}}) + "\n" + receipt("orphan", 200),
        ]
        errors = [json.dumps({"custom_id": "x", "error": {"code": "late"}})]
        report = reconcile_results(["x"], responses, errors)
        self.assertEqual(report["orphan_ids"], ["orphan"])
        self.assertEqual(report["summary"]["orphans"], 1)
        self.assertEqual(report["duplicate_ids"], ["x", "orphan"])
        self.assertEqual(report["summary"]["duplicates"], 2)
        # first receipt (200) wins over later 500 and error receipts
        self.assertEqual(report["ordered_records"][0]["status"], "succeeded")

    def test_http_error_code_resolution(self):
        r1 = receipt("h1", 429, {"error": {"code": "rate_limit_exceeded"}})
        r2 = receipt("h2", 503, {"error": {"type": "server_error"}})
        r3 = receipt("h3", 500, {})
        report = reconcile_results(["h1", "h2", "h3"], [r1 + "\n" + r2 + "\n" + r3])
        statuses = {r["custom_id"]: r for r in report["ordered_records"]}
        self.assertEqual(statuses["h1"]["error_code"], "rate_limit_exceeded")
        self.assertEqual(statuses["h2"]["error_code"], "server_error")
        self.assertEqual(statuses["h3"]["error_code"], "http_500")
        self.assertEqual(report["summary"]["http_failed"], 3)
        self.assertEqual(report["retry_ids"], ["h1", "h2", "h3"])

    def test_batch_error_receipts(self):
        e1 = json.dumps({"custom_id": "e1", "error": {"code": "expired", "message": "x"}})
        e2 = json.dumps({"custom_id": "e2", "error": "oops"})
        e3 = json.dumps({"custom_id": "e3", "response": None, "error": None})
        report = reconcile_results(["e1", "e2", "e3"], [], [e1 + "\n" + e2 + "\n" + e3])
        records = {r["custom_id"]: r for r in report["ordered_records"]}
        for cid in ("e1", "e2", "e3"):
            self.assertEqual(records[cid]["status"], "batch_error")
            self.assertIsNone(records[cid]["usage"])
        self.assertEqual(records["e1"]["error_code"], "expired")
        self.assertEqual(records["e2"]["error_code"], "batch_error")
        self.assertEqual(records["e3"]["error_code"], "batch_error")
        self.assertEqual(report["summary"]["batch_errored"], 3)
        self.assertEqual(report["malformed_lines"], [])

    def test_input_validation_raises(self):
        with self.assertRaises(BatchError):
            reconcile_results([], [])
        with self.assertRaises(BatchError):
            reconcile_results(["a", "a"], [])
        with self.assertRaises(BatchError):
            reconcile_results("nope", [])
        with self.assertRaises(BatchError):
            reconcile_results(["a"], "nope")
        with self.assertRaises(BatchError):
            reconcile_results(["a"], [], error_files=["x", 1])


class WorkflowTest(unittest.TestCase):
    def test_full_workflow_repacks_only_failures(self):
        lines = [embed_line("w-%d" % i, "t") for i in range(3)]
        responses = [
            receipt("w-1", 200, {"usage": {"prompt_tokens": 2}}),
            receipt("w-0", 503, {"error": {"type": "busy"}}),
        ]
        report = run_workflow(lines, responses, [], max_requests_per_shard=1)
        initial, reconcile, retry = (report["initial_pack"], report["reconcile"],
                                     report["retry_pack"])
        self.assertEqual(initial["summary"]["shard_count"], 3)
        self.assertEqual(reconcile["retry_ids"], ["w-0", "w-2"])
        self.assertEqual(retry["skipped_completed_ids"], ["w-1"])
        self.assertEqual(retry["shards"][0]["custom_ids"], ["w-0"])
        self.assertEqual(retry["shards"][1]["custom_ids"], ["w-2"])

    def test_failed_initial_pack_short_circuits(self):
        report = run_workflow([embed_line("bad", "")], [])
        self.assertEqual(report["initial_pack"]["status"], "failed")
        self.assertIsNone(report["reconcile"])
        self.assertIsNone(report["retry_pack"])


class EvaluateCaseSchemaTest(unittest.TestCase):
    def _invalid(self, case):
        report = evaluate_case(case, default_name="d")
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertTrue(report["error"])
        return report

    def test_invalid_case_shapes(self):
        self._invalid([])
        self._invalid({})
        self._invalid({"name": 7, "operations": []})
        self._invalid({"operations": "nope"})
        self._invalid({"operations": ["nope"]})
        self._invalid({"operations": [{"op": "frobnicate"}]})

    def test_invalid_pack_ops(self):
        base = embed_line("a", "x")
        self._invalid({"operations": [{"op": "pack", "jsonl": base,
                                       "jsonl_lines": [base]}]})
        self._invalid({"operations": [{"op": "pack"}]})
        self._invalid({"operations": [{"op": "pack", "jsonl": 5}]})
        self._invalid({"operations": [{"op": "pack", "jsonl_lines": ["x", 1]}]})
        self._invalid({"operations": [{"op": "pack", "jsonl": base, "mode": "loose"}]})
        self._invalid({"operations": [{"op": "pack", "jsonl": base,
                                       "max_shard_bytes": -1}]})
        self._invalid({"operations": [{"op": "pack", "jsonl": base,
                                       "max_requests_per_shard": True}]})
        self._invalid({"operations": [{"op": "pack", "jsonl": base, "allowed_urls": []}]})
        self._invalid({"operations": [{"op": "pack", "jsonl": base,
                                       "allowed_urls": ["bad"]}]})
        self._invalid({"operations": [{"op": "pack", "jsonl": base,
                                       "completed_ids": ["ok", 1]}]})

    def test_invalid_reconcile_ops(self):
        self._invalid({"operations": [{"op": "reconcile", "input_ids": [],
                                       "response_files": []}]})
        self._invalid({"operations": [{"op": "reconcile", "input_ids": ["a", "a"],
                                       "response_files": []}]})
        self._invalid({"operations": [{"op": "reconcile", "input_ids": ["a"]}]})
        self._invalid({"operations": [{"op": "reconcile", "input_ids": ["a"],
                                       "response_files": "x"}]})
        self._invalid({"operations": [{"op": "reconcile", "input_ids": ["a"],
                                       "response_files": [], "error_files": [1]}]})

    def test_default_name_and_valid_multi_op(self):
        report = evaluate_case({"operations": [
            {"op": "pack", "jsonl_lines": [embed_line("a", "x")]},
            {"op": "reconcile", "input_ids": ["a"],
             "response_files": [receipt("a", 200)]},
        ]})
        self.assertTrue(report["valid"])
        self.assertEqual(len(report["results"]), 2)


class StrictFixtureIntegrationTest(unittest.TestCase):
    def test_strict_fixture_end_to_end(self):
        case = json.loads((ROOT / "fixtures/strict_batch.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        results = report["results"]
        self.assertEqual(len(results), 9)

        strict_pack = results[0]
        self.assertEqual(strict_pack["status"], "failed")
        self.assertEqual(len(strict_pack["errors"]), 6)
        self.assertEqual(results[1]["status"], "partial")
        self.assertEqual([q["code"] for q in results[1]["quarantined"]],
                         ["duplicate_custom_id"])

        self.assertEqual(results[2]["summary"]["shard_count"], 2)
        self.assertEqual(results[3]["quarantined"][0]["code"],
                         "record_exceeds_max_bytes")
        self.assertEqual([s["request_count"] for s in results[4]["shards"]], [2, 2, 1])
        self.assertEqual(results[5]["skipped_completed_ids"], ["r-1", "r-3"])

        rec = results[6]
        self.assertEqual([r["custom_id"] for r in rec["ordered_records"]],
                         ["j-1", "j-2", "j-3", "j-4", "j-5"])
        self.assertEqual(rec["orphan_ids"], ["orphan-9"])
        self.assertEqual(rec["duplicate_ids"], ["j-3", "j-2"])
        self.assertEqual(rec["missing_ids"], ["j-5"])
        self.assertEqual(rec["retry_ids"], ["j-1", "j-4", "j-5"])
        self.assertEqual(rec["summary"]["usage"]["total_tokens"], 23)
        self.assertEqual(rec["summary"]["malformed_lines"], 1)

        workflow = results[7]
        self.assertEqual(workflow["retry_pack"]["skipped_completed_ids"], ["w-2"])
        self.assertEqual(workflow["retry_pack"]["summary"]["packed_records"], 2)
        self.assertIsNone(results[8]["reconcile"])
        self.assertIsNone(results[8]["retry_pack"])


class CliSmokeTest(unittest.TestCase):
    def _run(self, *argv):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "batch_check.py"), *argv],
            capture_output=True, text=True, cwd=str(ROOT))

    def test_strict_fixture_exit_zero(self):
        proc = self._run("fixtures/strict_batch.json", "fixtures/basic_batch.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertTrue(all(r["valid"] for r in reports))

    def test_no_args_exit_two(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 2)

    def test_invalid_case_exit_one(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"operations": [{"op": "unknown"}]}, handle)
            path = handle.name
        proc = self._run(path)
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(json.loads(proc.stdout)[0]["valid"])


if __name__ == "__main__":
    unittest.main()
