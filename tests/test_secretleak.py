import base64
import json
import subprocess
import sys
import unittest
from pathlib import Path

from secretleak import LeakError, evaluate_case, redact, scan

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def case(name, secrets, chunks, placeholders=None):
    doc = {"name": name, "secrets": secrets, "chunks": chunks}
    if placeholders is not None:
        doc["placeholders"] = placeholders
    return doc


def sec(sid, value, public_prefix=None):
    item = {"id": sid, "value": value}
    if public_prefix is not None:
        item["public_prefix"] = public_prefix
    return item


def chunk(index, content, kind="text"):
    return {"index": index, "kind": kind, "content": content}


def finding(rep, chunk_index):
    return [f for f in rep["findings"] if f["chunk_index"] == chunk_index]


class BasicAuditTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_secretleak.json")
        self.assertEqual(rep["leaked"], ["db", "gh"])
        self.assertEqual([(f["chunk_index"], f["path"], f["start"], f["end"]) for f in rep["findings"]],
                         [(0, None, 26, 41), (1, "/args/1", 0, 15), (1, "/env/GH_TOKEN", 0, 20)])
        self.assertEqual(rep["chunks"][0]["content"], "connect user=app password=[REDACTED:db] ok")
        self.assertEqual(json.loads(rep["chunks"][1]["content"])["env"], {"GH_TOKEN": "[REDACTED:gh]"})

    def test_prefix_alone_is_clean(self):
        rep = load("basic_secretleak.json")
        self.assertEqual(rep["chunks"][2]["content"], "token prefix ghp_ only, done")

    def test_missing_chunks(self):
        with self.assertRaises(LeakError):
            evaluate_case({"name": "t", "secrets": [{"id": "a", "value": "abcdefgh12"}], "chunks": []})


class StrictFixtureTest(unittest.TestCase):
    """The post-incident log: split tokens, percent-encoding and RFC 4648 forms."""

    def test_leaked_ids_exclude_placeholder_secret(self):
        rep = load("strict_secretleak.json")
        self.assertEqual(rep["leaked"], ["aws", "slack", "stripe"])
        self.assertNotIn("stub", rep["leaked"])

    def test_findings_are_fully_traceable(self):
        rep = load("strict_secretleak.json")
        rows = [(f["chunk_index"], f["path"], f["start"], f["end"],
                 f["secret_id"], f["encoding"], f["split"]) for f in rep["findings"]]
        self.assertEqual(rows, [
            (0, None, 31, 43, "stripe", "plain", True),
            (1, None, 0, 6, "stripe", "plain", True),
            (2, None, 19, 40, "slack", "url", False),
            (2, None, 49, 71, "aws", "base64", False),
            (3, "/a~1b/0", 0, 10, "stripe", "plain", False),
            (3, "/headers/x-api", 0, 24, "aws", "base64", False),
            (5, None, 8, 40, "aws", "hex", False),
        ])

    def test_split_token_is_redacted_on_every_chunk(self):
        rep = load("strict_secretleak.json")
        contents = {c["index"]: c["content"] for c in rep["chunks"]}
        self.assertEqual(contents[0], "curl -H 'Authorization: Bearer [REDACTED:stripe]")
        self.assertEqual(contents[1], "[REDACTED:stripe]' https://api.example")

    def test_encoded_forms_are_redacted_but_placeholders_remain(self):
        rep = load("strict_secretleak.json")
        contents = {c["index"]: c["content"] for c in rep["chunks"]}
        self.assertEqual(contents[2],
                         "redirect=/cb?token=[REDACTED:slack]&x=1 key=[REDACTED:aws]")
        self.assertEqual(contents[5], "hexdump [REDACTED:aws] sk_live_ only")
        json_chunk = json.loads(contents[3])
        self.assertEqual(json_chunk["note"], "key ${SECRET} masked ***")
        self.assertEqual(json_chunk["headers"]["x-api"], "[REDACTED:aws]")
        self.assertEqual(json_chunk["a/b"], ["[REDACTED:stripe]", "ok"])
        self.assertEqual(json_chunk["n"], 3)

    def test_json_pointer_escapes_tilde_and_slash(self):
        rep = load("strict_secretleak.json")
        paths = {f["path"] for f in rep["findings"] if f["chunk_index"] == 3}
        self.assertIn("/a~1b/0", paths)  # RFC 6901: "a/b" -> "a~1b"


class EncodingDetectionTest(unittest.TestCase):
    SECRETS = [sec("tok", "abcdefgh12345")]

    def test_plain_and_percent_encoding_are_detected(self):
        text = "a=abcdefgh12345 b=" + "".join(
            "%{:02X}".format(b) for b in b"abcdefgh12345") + " c=%61bcdefgh12345"
        hits = scan(text, self.SECRETS)
        by_enc = {}
        for start, end, sid, enc in hits:
            by_enc.setdefault(enc, []).append((start, end, sid))
        self.assertEqual(by_enc["plain"], [(2, 15, "tok")])
        self.assertEqual(len(by_enc["url"]), 2)  # fully and partially encoded
        self.assertTrue(all(s == "tok" for _, _, s in by_enc["url"]))

    def test_percent_hex_letters_are_case_insensitive(self):
        mixed = "token=" + "".join("%{:02x}".format(b) for b in b"abcdefgh12345")
        upper = "token=" + "".join("%{:02X}".format(b) for b in b"abcdefgh12345")
        self.assertEqual([h[3] for h in scan(mixed, self.SECRETS)], ["url"])
        self.assertEqual([h[3] for h in scan(upper, self.SECRETS)], ["url"])

    def test_base64_variants_with_and_without_padding(self):
        raw = b"abcdefgh12345"
        std, urlsafe = base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()
        for needle in (std, urlsafe, std.rstrip("="), urlsafe.rstrip("=")):
            hits = scan("bearer " + needle + " end", self.SECRETS)
            self.assertEqual(len(hits), 1, needle)
            self.assertEqual(hits[0][3], "base64")

    def test_urlsafe_base64_alphabet_is_supported(self):
        value = "sqcFI>vD.8a?"  # printable; base64 carries + and /, url-safe carries - and _
        raw = value.encode("ascii")
        std = base64.b64encode(raw).decode()
        urlsafe = base64.urlsafe_b64encode(raw).decode()
        self.assertIn("+", std)
        self.assertIn("/", std)
        self.assertIn("-", urlsafe)
        self.assertIn("_", urlsafe)
        for needle in (std, urlsafe, std.rstrip("="), urlsafe.rstrip("=")):
            rep = evaluate_case(case("u", [sec("u", value)], [chunk(0, "h " + needle + " x")]))
            self.assertEqual(rep["leaked"], ["u"], needle)
            self.assertEqual(rep["findings"][0]["encoding"], "base64")

    def test_hex_lower_and_upper_but_not_mixed_case(self):
        raw = b"abcdefgh12345"
        self.assertEqual(scan("x " + raw.hex(), self.SECRETS)[0][3], "hex")
        self.assertEqual(scan("x " + raw.hex().upper(), self.SECRETS)[0][3], "hex")
        mixed = raw.hex()[:-1] + ("A" if raw.hex()[-1] != "a" else "B")
        self.assertEqual(scan("x " + mixed, self.SECRETS), [])

    def test_private_part_behind_public_prefix_is_detected(self):
        secrets = [sec("gh", "ghp_k8Zq1mN4vB7xR2tY", "ghp_")]
        hits = scan("log 9f... k8Zq1mN4vB7xR2tY tail", secrets)
        self.assertEqual([(h[2], h[3]) for h in hits], [("gh", "plain")])
        # prefix alone never matches
        self.assertEqual(scan("only ghp_ here", secrets), [])

    def test_private_part_inside_full_match_is_not_reported_twice(self):
        secrets = [sec("gh", "ghp_k8Zq1mN4vB7xR2tY", "ghp_")]
        hits = scan("x ghp_k8Zq1mN4vB7xR2tY y", secrets)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][:3], (2, 22, "gh"))


class FalsePositiveTest(unittest.TestCase):
    def test_placeholder_valued_secret_is_never_audited(self):
        secrets = [sec("stub", "${SECRET}")]
        rep = evaluate_case(case("c", secrets, [chunk(0, "key ${SECRET} end")], ["${SECRET}"]))
        self.assertEqual(rep["leaked"], [])
        self.assertEqual(rep["findings"], [])
        self.assertEqual(rep["chunks"][0]["content"], "key ${SECRET} end")

    def test_hit_inside_placeholder_interval_is_suppressed(self):
        secrets = [sec("tok", "abcdefgh12345")]
        rep = evaluate_case(case("c", secrets,
                                 [chunk(0, "wrap <abcdefgh12345> then abcdefgh12345")],
                                 ["<abcdefgh12345>"]))
        # only the second, unwrapped occurrence is reported
        self.assertEqual(len(rep["findings"]), 1)
        self.assertEqual(rep["findings"][0]["start"], 26)
        self.assertIn("<abcdefgh12345>", rep["chunks"][0]["content"])

    def test_placeholders_inside_json_strings_are_left_untouched(self):
        secrets = [sec("tok", "abcdefgh12345"), sec("stub", "${SECRET}")]
        doc = json.dumps({"note": "x abcdefgh12345 y", "conf": "${SECRET}"})
        rep = evaluate_case(case("c", secrets, [chunk(0, doc, "json")], ["${SECRET}"]))
        out = json.loads(rep["chunks"][0]["content"])
        self.assertEqual(out["note"], "x [REDACTED:tok] y")
        self.assertEqual(out["conf"], "${SECRET}")


class SplitChunkTest(unittest.TestCase):
    def test_cross_chunk_hit_recorded_on_each_chunk_with_split_flag(self):
        secrets = [sec("tok", "abcdefgh12345")]
        chunks = [chunk(0, "pre abcd"), chunk(1, "efgh12345 post")]
        rep = evaluate_case(case("c", secrets, chunks))
        self.assertEqual([(f["chunk_index"], f["start"], f["end"], f["split"]) for f in rep["findings"]],
                         [(0, 4, 8, True), (1, 0, 9, True)])
        self.assertEqual(rep["chunks"][0]["content"], "pre [REDACTED:tok]")
        self.assertEqual(rep["chunks"][1]["content"], "[REDACTED:tok] post")

    def test_non_consecutive_indexes_break_the_stream(self):
        secrets = [sec("tok", "abcdefgh12345")]
        chunks = [chunk(0, "pre abcd"), chunk(2, "efgh12345 post")]
        rep = evaluate_case(case("c", secrets, chunks))
        self.assertEqual(rep["findings"], [])
        self.assertEqual(rep["chunks"][0]["content"], "pre abcd")

    def test_json_chunk_breaks_the_text_run(self):
        secrets = [sec("tok", "abcdefgh12345")]
        chunks = [chunk(0, "pre abcd"), chunk(1, json.dumps({"a": "efgh12345"}), "json")]
        rep = evaluate_case(case("c", secrets, chunks))
        self.assertEqual(rep["findings"], [])  # neither half is a full token


class RedactionTest(unittest.TestCase):
    def test_overlapping_spans_merge_into_one_marker(self):
        text = "abcdefgh12345XYZ"
        # earlier start wins; the merged span covers both hits and all bytes between
        out = redact(text, [(0, 8, "a"), (4, 13, "b")])
        self.assertEqual(out, "[REDACTED:a]XYZ")
        # bytes only covered by the later span are swallowed by the merged marker
        out2 = redact(text, [(0, 4, "a"), (4, 13, "b")])
        self.assertEqual(out2, "[REDACTED:a]XYZ")

    def test_non_overlapping_spans_each_get_a_marker(self):
        self.assertEqual(redact("xxabcdefghxx", [(2, 10, "t")]), "xx[REDACTED:t]xx")

    def test_adjacent_overlaps_inside_audit_run(self):
        secrets = [sec("a", "abcdefgh12345"), sec("b", "gh12345ZZ")]
        rep = evaluate_case(case("c", secrets, [chunk(0, "p abcdefgh12345ZZ q")]))
        self.assertEqual(rep["chunks"][0]["content"], "p [REDACTED:a] q")


class JsonHandlingTest(unittest.TestCase):
    def test_only_string_values_are_scanned_and_compact_output(self):
        secrets = [sec("tok", "abcdefgh12345")]
        doc = '{"name":"abcdefgh12345","n":3,"flag":true,"nil":null,"arr":[1,"abcdefgh12345"]}'
        rep = evaluate_case(case("c", secrets, [chunk(0, doc, "json")]))
        out = rep["chunks"][0]["content"]
        self.assertNotIn(" ", out)  # compact RFC 8259 serialization
        parsed = json.loads(out)
        self.assertEqual(parsed["name"], "[REDACTED:tok]")
        self.assertEqual(parsed["arr"][1], "[REDACTED:tok]")
        self.assertEqual(parsed["n"], 3)
        self.assertIs(parsed["flag"], True)
        self.assertIsNone(parsed["nil"])
        paths = sorted(f["path"] for f in rep["findings"])
        self.assertEqual(paths, ["/arr/1", "/name"])

    def test_offsets_are_relative_to_decoded_string(self):
        secrets = [sec("tok", "abcdefgh12345")]
        doc = json.dumps({"msg": "x:abcdefgh12345:y", "u": "line\nabcdefgh12345"})
        rep = evaluate_case(case("c", secrets, [chunk(0, doc, "json")]))
        by_path = {f["path"]: (f["start"], f["end"]) for f in rep["findings"]}
        self.assertEqual(by_path["/msg"], (2, 15))
        self.assertEqual(by_path["/u"], (5, 18))  # measured on the decoded value

    def test_non_ascii_is_preserved_not_escaped(self):
        secrets = [sec("tok", "abcdefgh12345")]
        doc = json.dumps({"msg": "凭证 abcdefgh12345 结束"}, ensure_ascii=False)
        rep = evaluate_case(case("c", secrets, [chunk(0, doc, "json")]))
        self.assertIn("凭证 [REDACTED:tok] 结束", rep["chunks"][0]["content"])

    def test_invalid_json_text_is_rejected(self):
        with self.assertRaises(LeakError):
            evaluate_case(case("c", [sec("tok", "abcdefgh12345")], [chunk(0, "{oops}", "json")]))


class SchemaValidationTest(unittest.TestCase):
    def test_bad_inputs_raise_leak_error(self):
        good_secret = sec("ok", "abcdefgh12")
        bad_cases = [
            {},
            {"name": "", "secrets": [good_secret], "chunks": [chunk(0, "x")]},
            {"name": "n", "secrets": [], "chunks": [chunk(0, "x")]},
            {"name": "n", "secrets": [sec("bad id", "abcdefgh12")], "chunks": [chunk(0, "x")]},
            {"name": "n", "secrets": [sec("s", "short")], "chunks": [chunk(0, "x")]},
            {"name": "n", "secrets": [sec("s", "has space12")], "chunks": [chunk(0, "x")]},
            {"name": "n", "secrets": [good_secret, good_secret], "chunks": [chunk(0, "x")]},
            {"name": "n", "secrets": [sec("gh", "ghp_k8Zq1mN4vB7xR2tY", "ghp_")],
             "chunks": [chunk(0, "x")], "placeholders": "nope"},
        ]
        for doc in bad_cases:
            with self.assertRaises(LeakError):
                evaluate_case(doc)

    def test_public_prefix_rules(self):
        with self.assertRaises(LeakError):  # not a prefix
            evaluate_case(case("c", [sec("gh", "ghp_k8Zq1mN4vB7xR2tY", "xxx")], [chunk(0, "x")]))
        with self.assertRaises(LeakError):  # fewer than 6 private chars
            evaluate_case(case("c", [sec("gh", "ghp_12345", "ghp_")], [chunk(0, "x")]))

    def test_duplicate_or_negative_chunk_index_is_rejected(self):
        with self.assertRaises(LeakError):
            evaluate_case(case("c", [sec("ok", "abcdefgh12")], [chunk(0, "a"), chunk(0, "b")]))
        with self.assertRaises(LeakError):
            evaluate_case(case("c", [sec("ok", "abcdefgh12")], [chunk(-1, "a")]))


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "secretleak_check.py", *args],
            cwd=ROOT, capture_output=True, text=True, check=False)

    def test_reports_are_ordered_like_arguments(self):
        proc = self.run_cli("fixtures/basic_secretleak.json", "fixtures/strict_secretleak.json")
        self.assertEqual(proc.returncode, 0)
        names = [r["file"] for r in json.loads(proc.stdout)]
        self.assertEqual(names, ["basic_secretleak.json", "strict_secretleak.json"])

    def test_no_arguments_prints_usage_and_exits_2(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr.lower())

    def test_invalid_file_yields_valid_false_and_exit_1(self):
        target = ROOT / "fixtures" / "_tmp_bad.json"
        target.write_text('{"name": "x", "secrets": [], "chunks": []}', encoding="utf-8")
        try:
            proc = self.run_cli("fixtures/_tmp_bad.json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)[0]
            self.assertFalse(report["valid"])
            self.assertIsNone(report["findings"])
            self.assertIsNotNone(report["error"])
        finally:
            target.unlink()


if __name__ == "__main__":
    unittest.main()
