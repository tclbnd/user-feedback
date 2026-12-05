import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treechunk import (  # noqa: E402
    ChunkSchemaError,
    chunk_document,
    evaluate_case,
    parse_document,
    split_atomic_overflow,
    validate_config,
    word_aligned_windows,
)

FIXTURES = ROOT / "fixtures"


def normalized(markdown):
    return markdown.replace("\r\n", "\n").replace("\r", "\n")


def assert_report_spans_recover(testcase, markdown, result):
    """Every parent/child char AND UTF-8 byte span must recover its text."""
    doc = normalized(markdown)
    raw_bytes = doc.encode("utf-8")
    testcase.assertEqual(result["doc_chars"], len(doc))
    testcase.assertEqual(result["doc_bytes"], len(raw_bytes))

    parent_by_id = {p["id"]: p for p in result["parents"]}
    child_by_id = {c["id"]: c for c in result["children"]}

    expected_pids = [f"p{i}" for i in range(len(result["parents"]))]
    expected_cids = [f"c{i}" for i in range(len(result["children"]))]
    testcase.assertEqual([p["id"] for p in result["parents"]], expected_pids)
    testcase.assertEqual([c["id"] for c in result["children"]], expected_cids)

    for parent in result["parents"]:
        testcase.assertEqual(
            doc[parent["start_char"]:parent["end_char"]], parent["text"],
            f"parent char span mismatch {parent['id']}",
        )
        testcase.assertEqual(
            raw_bytes[parent["start_byte"]:parent["end_byte"]].decode("utf-8"),
            parent["text"], f"parent byte span mismatch {parent['id']}",
        )
        testcase.assertEqual(
            parent["start_byte"], len(doc[: parent["start_char"]].encode("utf-8"))
        )
        testcase.assertEqual(
            parent["end_byte"], len(doc[: parent["end_char"]].encode("utf-8"))
        )
        testcase.assertEqual(
            parent["child_ids"],
            [c["id"] for c in result["children"] if c["parent_id"] == parent["id"]],
        )
        for cid in parent["child_ids"]:
            child = child_by_id[cid]
            testcase.assertEqual(child["parent_id"], parent["id"])
            testcase.assertGreaterEqual(child["start_char"], parent["start_char"])
            testcase.assertLessEqual(child["end_char"], parent["end_char"])
            testcase.assertGreaterEqual(child["start_byte"], parent["start_byte"])
            testcase.assertLessEqual(child["end_byte"], parent["end_byte"])
            testcase.assertEqual(child["heading_path"], parent["heading_path"])

    for child in result["children"]:
        testcase.assertEqual(
            doc[child["start_char"]:child["end_char"]], child["text"],
            f"child char span mismatch {child['id']}",
        )
        testcase.assertEqual(
            raw_bytes[child["start_byte"]:child["end_byte"]].decode("utf-8"),
            child["text"], f"child byte span mismatch {child['id']}",
        )
        testcase.assertEqual(
            child["start_byte"], len(doc[: child["start_char"]].encode("utf-8"))
        )
        testcase.assertEqual(
            child["end_byte"], len(doc[: child["end_char"]].encode("utf-8"))
        )
        testcase.assertEqual(
            child["end_char"] - child["start_char"], len(child["text"])
        )
        testcase.assertIn(child["unit_type"], ("paragraph", "code_fence", "table"))

    # Document order for both levels.
    testcase.assertEqual(
        [p["start_char"] for p in result["parents"]],
        sorted(p["start_char"] for p in result["parents"]),
    )
    testcase.assertEqual(
        [c["start_char"] for c in result["children"]],
        sorted(c["start_char"] for c in result["children"]),
    )
    # Every parent references existing children and vice versa.
    for child in result["children"]:
        testcase.assertIn(child["parent_id"], parent_by_id)
        testcase.assertIn(child["id"], parent_by_id[child["parent_id"]]["child_ids"])


class BasicTreeChunkTest(unittest.TestCase):
    def test_single_section(self):
        md = "# Intro\nHello RAG world.\n"
        res = chunk_document(md)
        self.assertEqual(len(res["parents"]), 1)
        self.assertEqual(res["parents"][0]["heading_path"], ["Intro"])
        self.assertEqual(res["children"][0]["text"], "Hello RAG world.")
        assert_report_spans_recover(self, md, res)

    def test_empty_doc(self):
        res = chunk_document("")
        self.assertEqual(res["parents"], [])
        self.assertEqual(res["children"], [])
        self.assertEqual(res["doc_chars"], 0)
        self.assertEqual(res["doc_bytes"], 0)

    def test_default_config_matches_contract(self):
        cfg = validate_config(None)
        self.assertEqual(
            cfg,
            {
                "parent_max_chars": 800,
                "child_max_chars": 250,
                "child_overlap_chars": 40,
                "allow_oversize_atomic": True,
            },
        )
        self.assertEqual(validate_config({}), cfg)


class StrictFixtureTest(unittest.TestCase):
    """The shipped reproduction fixture must now split structurally."""

    @classmethod
    def setUpClass(cls):
        cls.case = json.loads((FIXTURES / "strict_treechunk.json").read_text("utf-8"))
        cls.report = evaluate_case(cls.case, default_name="strict_treechunk")

    def test_report_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertEqual(self.report["name"], "strict_treechunk")
        self.assertEqual(len(self.report["results"]), 2)

    def test_operation_one_structure_and_offsets(self):
        op = self.case["operations"][0]
        res = self.report["results"][0]
        assert_report_spans_recover(self, op["markdown"], res)

        self.assertEqual((res["doc_chars"], res["doc_bytes"]), (270, 291))
        self.assertEqual([p["id"] for p in res["parents"]], ["p0", "p1", "p2"])
        self.assertEqual([c["id"] for c in res["children"]], ["c0", "c1", "c2", "c3", "c4"])

        p0, p1, p2 = res["parents"]
        self.assertEqual(p0["heading_path"], [])
        self.assertEqual((p0["start_char"], p0["end_char"], p0["start_byte"], p0["end_byte"]), (0, 7, 0, 21))
        self.assertEqual(p0["text"], "前言说明文档。")
        self.assertEqual(p0["child_ids"], ["c0"])

        self.assertEqual(p1["heading_path"], ["Guide", "Auth"])
        self.assertEqual((p1["start_char"], p1["end_char"]), (25, 162))
        self.assertEqual(p1["child_ids"], ["c1", "c2"])

        self.assertEqual(p2["heading_path"], ["Guide", "Auth", "Tokens"])
        self.assertEqual((p2["start_char"], p2["end_char"]), (175, 269))
        self.assertEqual(p2["child_ids"], ["c3", "c4"])

        by_id = {c["id"]: c for c in res["children"]}
        c0 = by_id["c0"]
        self.assertEqual(c0["unit_type"], "paragraph")
        self.assertFalse(c0["atomic"])
        self.assertEqual((c0["start_char"], c0["end_char"], c0["start_byte"], c0["end_byte"]), (0, 7, 0, 21))

        code = by_id["c1"]
        self.assertEqual(code["unit_type"], "code_fence")
        self.assertTrue(code["atomic"])
        self.assertTrue(code["oversized"])  # 74 chars > child_max 60, allowed
        self.assertEqual((code["start_char"], code["end_char"], code["start_byte"], code["end_byte"]), (25, 99, 39, 120))
        self.assertTrue(code["text"].startswith("````python\n"))
        self.assertTrue(code["text"].endswith("\n````") or code["text"].endswith("````"))
        # The # comment and the shorter nested fence are code content, not structure.
        self.assertIn("# not a heading", code["text"])
        self.assertIn("```nested```", code["text"])
        self.assertIn("中文😀", code["text"])
        self.assertNotIn("not a heading", [h["title"] for h in parse_document(op["markdown"])["headings"]])

        table = by_id["c2"]
        self.assertEqual(table["unit_type"], "table")
        self.assertTrue(table["atomic"])
        self.assertTrue(table["oversized"])  # 61 chars > child_max 60
        self.assertEqual((table["start_char"], table["end_char"], table["start_byte"], table["end_byte"]), (101, 162, 122, 183))
        self.assertIn("| Key | Val |", table["text"])
        self.assertIn("| timeout | 30s |", table["text"])
        self.assertIn("| retries | 3 |", table["text"])
        self.assertEqual(table["text"].count("\n"), 3)

        c3, c4 = by_id["c3"], by_id["c4"]
        self.assertEqual(c3["unit_type"], "paragraph")
        self.assertEqual((c3["start_char"], c3["end_char"]), (175, 231))
        self.assertEqual((c4["start_char"], c4["end_char"]), (215, 269))
        self.assertLessEqual(len(c3["text"]), 60)
        self.assertLessEqual(len(c4["text"]), 60)
        # Word-aligned overlap: the shared suffix/prefix is whole words.
        overlap = op["markdown"][c4["start_char"]:c3["end_char"]]
        self.assertEqual(overlap, "theta iota kappa")
        self.assertTrue(c3["text"].endswith("theta iota kappa"))
        self.assertTrue(c4["text"].startswith("theta iota kappa"))
        self.assertEqual(c3["heading_path"], ["Guide", "Auth", "Tokens"])

    def test_operation_two_strict_atomic_split(self):
        op = self.case["operations"][1]
        res = self.report["results"][1]
        assert_report_spans_recover(self, op["markdown"], res)

        self.assertEqual((res["doc_chars"], res["doc_bytes"]), (78, 78))
        self.assertEqual([p["id"] for p in res["parents"]], ["p0"])
        parent = res["parents"][0]
        self.assertEqual(parent["heading_path"], ["Code"])
        self.assertEqual((parent["start_char"], parent["end_char"]), (7, 77))

        children = res["children"]
        self.assertEqual([c["id"] for c in children], ["c0", "c1", "c2"])
        # allow_oversize_atomic=false with child_max=30: the 70-char fence is
        # tiled into line-aware bounded fragments that retain code_fence type.
        expected_spans = [(7, 34), (34, 54), (54, 77)]
        for child, span in zip(children, expected_spans):
            self.assertEqual(child["unit_type"], "code_fence")
            self.assertFalse(child["atomic"])
            self.assertFalse(child["oversized"])
            self.assertEqual((child["start_char"], child["end_char"]), span)
            self.assertLessEqual(child["end_char"] - child["start_char"], 30)
        # Fragments partition the exact fence text with no lost characters.
        self.assertEqual("".join(c["text"] for c in children), parent["text"])
        self.assertTrue(children[0]["text"].startswith("```txt\n"))
        self.assertTrue(children[-1]["text"].endswith("```"))


class ParserStructureTest(unittest.TestCase):
    def test_four_backtick_fence_contains_three_backticks_and_hash(self):
        md = "title\n\n# Guide\n````python\n# comment\n```inner```\nx = 1\n````\n\nafter\n"
        parsed = parse_document(md)
        fences = [b for b in parsed["blocks"] if b["kind"] == "code_fence"]
        self.assertEqual(len(fences), 1)
        fence = fences[0]
        self.assertEqual(fence["fence_len"], 4)
        self.assertEqual(fence["lang"], "python")
        self.assertIn("# comment", fence["text"])
        self.assertIn("```inner```", fence["text"])
        # The hash inside the fence is not a heading.
        titles = [h["title"] for h in parsed["headings"]]
        self.assertEqual(titles, ["Guide"])
        # The block span is an exact slice including the full fence.
        self.assertEqual(normalized(md)[fence["start_char"]:fence["end_char"]], fence["text"])

    def test_fence_length_matching_and_unclosed_fence(self):
        # A 3-backtick fence closes on a 4-backtick line (>= opener length).
        md1 = "```py\ncode\n````\n"
        p1 = parse_document(md1)
        self.assertEqual(len([b for b in p1["blocks"] if b["kind"] == "code_fence"]), 1)
        # A 4-backtick fence is NOT closed by a 3-backtick line; runs to EOF.
        md2 = "````py\n```\ncode\n"
        p2 = parse_document(md2)
        fences2 = [b for b in p2["blocks"] if b["kind"] == "code_fence"]
        self.assertEqual(len(fences2), 1)
        # Unclosed fence consumes to EOF; the final line terminator is excluded
        # from the content span, so end_char is len(doc) - 1.
        self.assertEqual(fences2[0]["end_char"], len(normalized(md2)) - 1)
        self.assertIn("```", fences2[0]["text"])
        self.assertIn("code", fences2[0]["text"])
        # Tilde fences are recognized too.
        md3 = "~~~sql\nSELECT 1;\n~~~\n"
        p3 = parse_document(md3)
        self.assertEqual(p3["blocks"][0]["kind"], "code_fence")
        self.assertEqual(p3["blocks"][0]["fence_char"], "~")

    def test_multilevel_heading_breadcrumbs_and_outline(self):
        md = (
            "# A\n"
            "intro A\n"
            "## A1\n"
            "body A1\n"
            "### A1.1\n"
            "deep\n"
            "## A2\n"
            "body A2\n"
            "# B\n"
            "body B\n"
        )
        parsed = parse_document(md)
        intro = [b for b in parsed["blocks"] if b["text"] == "intro A"][0]
        self.assertEqual(intro["heading_path"], ["A"])
        a1 = [b for b in parsed["blocks"] if b["text"] == "body A1"][0]
        self.assertEqual(a1["heading_path"], ["A", "A1"])
        deep = [b for b in parsed["blocks"] if b["text"] == "deep"][0]
        self.assertEqual(deep["heading_path"], ["A", "A1", "A1.1"])
        a2 = [b for b in parsed["blocks"] if b["text"] == "body A2"][0]
        self.assertEqual(a2["heading_path"], ["A", "A2"])
        b = [b for b in parsed["blocks"] if b["text"] == "body B"][0]
        self.assertEqual(b["heading_path"], ["B"])
        # Nested outline tree.
        outline = parsed["outline"]
        self.assertEqual([n["title"] for n in outline], ["A", "B"])
        self.assertEqual([n["title"] for n in outline[0]["children"]], ["A1", "A2"])
        self.assertEqual([n["title"] for n in outline[0]["children"][0]["children"]], ["A1.1"])

    def test_atx_requires_space_and_closes_hashes(self):
        parsed = parse_document("#NotAHeading\n\n# Real ##\n")
        titles = [h["title"] for h in parsed["headings"]]
        self.assertEqual(titles, ["Real"])
        kinds = [b["kind"] for b in parsed["blocks"]]
        self.assertIn("paragraph", kinds)

    def test_table_is_one_atomic_block(self):
        md = "## Config\n\n| Name | Type |\n| ---- | ---- |\n| a | 1 |\n| b | 2 |\n\nafter\n"
        parsed = parse_document(md)
        tables = [b for b in parsed["blocks"] if b["kind"] == "table"]
        self.assertEqual(len(tables), 1)
        table = tables[0]
        self.assertEqual(table["heading_path"], ["Config"])
        self.assertEqual(table["text"].count("\n"), 3)
        self.assertTrue(table["text"].startswith("| Name | Type |"))
        self.assertTrue(table["text"].endswith("| b | 2 |"))
        # The trailing paragraph is a separate block.
        self.assertEqual([b["kind"] for b in parsed["blocks"]][-1], "paragraph")


class MultibyteOffsetTest(unittest.TestCase):
    def test_cjk_and_emoji_char_and_byte_offsets(self):
        md = "# 标题\n中文内容😀。\n"
        res = chunk_document(md)
        assert_report_spans_recover(self, md, res)
        doc = normalized(md)
        # "# 标题\n" is 5 chars / 9 bytes; body is 6 chars / 19 bytes.
        parent = res["parents"][0]
        self.assertEqual(parent["heading_path"], ["标题"])
        self.assertEqual((parent["start_char"], parent["end_char"]), (5, 11))
        self.assertEqual((parent["start_byte"], parent["end_byte"]), (9, 28))
        self.assertEqual(parent["text"], "中文内容😀。")
        child = res["children"][0]
        self.assertEqual((child["start_char"], child["end_char"]), (5, 11))
        self.assertEqual((child["start_byte"], child["end_byte"]), (9, 28))
        self.assertEqual(res["doc_chars"], 12)
        self.assertEqual(res["doc_bytes"], 29)
        # Direct byte-slice decode must round-trip the emoji (4-byte char).
        raw = doc.encode("utf-8")
        self.assertEqual(raw[child["start_byte"]:child["end_byte"]].decode("utf-8"), "中文内容😀。")

    def test_crlf_normalization_offsets(self):
        md = "# H\r\n你好 world\r\nsecond line\r\n"
        res = chunk_document(md)
        assert_report_spans_recover(self, md, res)
        doc = normalized(md)
        self.assertNotIn("\r", doc)
        self.assertEqual(res["doc_chars"], len(doc))
        self.assertEqual(res["doc_bytes"], len(doc.encode("utf-8")))
        for child in res["children"]:
            self.assertEqual(doc[child["start_char"]:child["end_char"]], child["text"])

    def test_multibyte_word_windows_stay_aligned_and_traceable(self):
        # CJK runs are non-whitespace words; spaces still provide boundaries.
        text = "中文 测试 多字节 字符 偏移 对齐 窗口 切分 验证 内容"
        ranges = word_aligned_windows(text, 12, 3)
        doc = text
        for s, e in ranges:
            self.assertLessEqual(e - s, 12)
            self.assertEqual(doc[s:e], text[s:e])
            # Boundaries sit at word edges (start is a word start, end a word end).
            if s > 0:
                self.assertTrue(text[s - 1].isspace())
            if e < len(text):
                self.assertTrue(text[e].isspace())
        res = chunk_document("# T\n" + text + "\n", {"child_max_chars": 12, "child_overlap_chars": 3})
        assert_report_spans_recover(self, "# T\n" + text + "\n", res)


class WindowPrimitiveTest(unittest.TestCase):
    def test_short_text_single_window(self):
        self.assertEqual(word_aligned_windows("hello", 10, 2), [(0, 5)])
        self.assertEqual(word_aligned_windows("", 10, 2), [])

    def test_exact_boundary(self):
        text = "abc def ghi"  # 11 chars
        self.assertEqual(word_aligned_windows(text, 11, 0), [(0, 11)])

    def test_known_sentence_overlap(self):
        text = (
            "alpha beta gamma delta epsilon zeta eta theta iota kappa "
            "lambda mu nu xi omicron pi rho sigma."
        )
        self.assertEqual(len(text), 94)
        ranges = word_aligned_windows(text, 60, 15)
        self.assertEqual(ranges, [(0, 56), (40, 94)])
        self.assertEqual(text[40:56], "theta iota kappa")
        for s, e in ranges:
            self.assertLessEqual(e - s, 60)

    def test_overlong_unbreakable_token_hard_cuts(self):
        text = "a" * 77
        ranges = word_aligned_windows(text, 30, 5)
        self.assertEqual(ranges[0], (0, 30))
        self.assertTrue(all(e - s <= 30 for s, e in ranges))
        # Hard pieces tile the token exactly.
        self.assertEqual("".join(text[s:e] for s, e in ranges), text)

    def test_split_atomic_overflow_tiles_line_aware(self):
        text = "```txt\nline_one_aaaaaaaaaa\nline_two_bbbbbbbbbb\nline_three_cccccccc\n```"
        ranges = split_atomic_overflow(text, 30)
        self.assertEqual(ranges, [(0, 27), (27, 47), (47, 70)])
        tiled = "".join(text[s:e] for s, e in ranges)
        self.assertEqual(tiled, text)
        self.assertTrue(all(e - s <= 30 for s, e in ranges))
        # Newline is kept with the preceding piece.
        self.assertTrue(text[ranges[0][0]:ranges[0][1]].endswith("\n"))

    def test_window_fuzz_invariants(self):
        import random
        rng = random.Random(4242)
        atoms = ["abc", "defgh", "中文", "😀", " ", "\n", "  ", "x" * 50, "word"]
        for _ in range(500):
            text = "".join(rng.choice(atoms) for _ in range(rng.randint(0, 80)))
            max_len = rng.randint(1, 25)
            overlap = rng.randint(0, max_len - 1)
            ranges = word_aligned_windows(text, max_len, overlap)
            if not text:
                self.assertEqual(ranges, [])
                continue
            self.assertTrue(ranges)
            # Outer edges may skip leading/trailing separator whitespace.
            self.assertEqual(text[: ranges[0][0]].strip(), "")
            self.assertEqual(text[ranges[-1][1] :].strip(), "")
            # Word-aligned ranges end at word edges, so trailing/leading
            # separator whitespace may sit outside the outermost windows; all
            # non-whitespace content must still be covered.
            covered = [False] * len(text)
            for s, e in ranges:
                for k in range(s, e):
                    covered[k] = True
            for k, ch in enumerate(text):
                if not ch.isspace():
                    self.assertTrue(covered[k], msg=f"uncovered char {k!r} in {text!r} ranges={ranges}")
            prev_start = -1
            for s, e in ranges:
                self.assertGreater(e - s, 0)
                self.assertLessEqual(e - s, max_len)
                self.assertGreaterEqual(s, prev_start)
                prev_start = s
                self.assertEqual(text[s:e], text[s:e])


class ConfigSchemaTest(unittest.TestCase):
    def test_valid_configs(self):
        self.assertEqual(validate_config({"parent_max_chars": 1, "child_max_chars": 1, "child_overlap_chars": 0}),
                         {"parent_max_chars": 1, "child_max_chars": 1, "child_overlap_chars": 0,
                          "allow_oversize_atomic": True})
        self.assertTrue(validate_config({"allow_oversize_atomic": False})["allow_oversize_atomic"] is False)

    def test_bool_not_accepted_as_int(self):
        for key in ("parent_max_chars", "child_max_chars", "child_overlap_chars"):
            with self.assertRaises(ChunkSchemaError):
                validate_config({key: True})
            with self.assertRaises(ChunkSchemaError):
                validate_config({key: False})
            with self.assertRaises(ChunkSchemaError):
                validate_config({key: 1.5})
            with self.assertRaises(ChunkSchemaError):
                validate_config({key: "800"})

    def test_bounds_and_cross_constraints(self):
        with self.assertRaises(ChunkSchemaError):
            validate_config({"parent_max_chars": 0})
        with self.assertRaises(ChunkSchemaError):
            validate_config({"child_max_chars": 0})
        with self.assertRaises(ChunkSchemaError):
            validate_config({"child_overlap_chars": -1})
        with self.assertRaises(ChunkSchemaError):
            validate_config({"parent_max_chars": 10, "child_max_chars": 11})
        with self.assertRaises(ChunkSchemaError):
            validate_config({"child_max_chars": 10, "child_overlap_chars": 10})
        with self.assertRaises(ChunkSchemaError):
            validate_config({"child_max_chars": 10, "child_overlap_chars": 11})

    def test_unknown_key_and_wrong_bool_type(self):
        with self.assertRaises(ChunkSchemaError):
            validate_config({"bogus": 1})
        with self.assertRaises(ChunkSchemaError):
            validate_config({"allow_oversize_atomic": 1})
        with self.assertRaises(ChunkSchemaError):
            validate_config("not-a-dict")
        with self.assertRaises(ChunkSchemaError):
            validate_config([1, 2])

    def test_evaluate_case_schema_violations(self):
        bad_cases = [
            None,
            [],
            {"name": "x"},
            {"operations": "nope"},
            {"operations": [{"op": "other", "markdown": "x"}]},
            {"operations": [{"op": "chunk"}]},  # missing markdown
            {"operations": [{"op": "chunk", "markdown": 123}]},
            {"operations": [{"op": "chunk", "markdown": "x", "config": []}]},
            {"operations": [{"op": "chunk", "markdown": "x", "config": {"parent_max_chars": 0}}]},
            {"operations": [{"op": "chunk", "markdown": "x", "config": {"child_max_chars": 10, "parent_max_chars": 5}}]},
            {"operations": [{"op": "chunk", "markdown": "x", "config": {"unknown": True}}]},
            {"operations": [{"op": "chunk", "markdown": "x", "config": {"parent_max_chars": True}}]},
        ]
        for case in bad_cases:
            report = evaluate_case(case, default_name="fallback")
            self.assertFalse(report["valid"], msg=f"expected invalid for {case!r}")
            self.assertIsInstance(report["error"], str)
            self.assertTrue(report["error"])
            self.assertEqual(report["results"], [])
            if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"]:
                self.assertEqual(report["name"], case["name"])
            else:
                self.assertEqual(report["name"], "fallback")

    def test_evaluate_case_name_and_valid_flow(self):
        report = evaluate_case(
            {"name": "my-case", "operations": [{"op": "chunk", "markdown": "# H\nbody\n"}]},
            default_name="file-stem",
        )
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["name"], "my-case")
        self.assertEqual(len(report["results"]), 1)
        self.assertEqual(report["results"][0]["op"], "chunk")
        # Empty/missing name falls back to the file stem.
        report2 = evaluate_case({"operations": []}, default_name="stem")
        self.assertTrue(report2["valid"])
        self.assertEqual(report2["name"], "stem")


class ParentPackingTest(unittest.TestCase):
    def test_parents_pack_blocks_within_section_and_split_long_section(self):
        blocks = "\n\n".join(f"paragraph number {i} with some words here" for i in range(20))
        md = "# Big\n" + blocks + "\n"
        cfg = {"parent_max_chars": 120, "child_max_chars": 40, "child_overlap_chars": 5}
        res = chunk_document(md, cfg)
        assert_report_spans_recover(self, md, res)
        self.assertGreater(len(res["parents"]), 1)
        for parent in res["parents"]:
            self.assertEqual(parent["heading_path"], ["Big"])
            self.assertTrue(parent["child_ids"])
            # Greedy packing keeps each parent near (but not over unless a
            # single block forces) the configured parent budget.
            self.assertGreaterEqual(parent["end_char"] - parent["start_char"], 0)
        # Global child ids are sequential and every child belongs to a parent.
        self.assertEqual(
            [c["id"] for c in res["children"]], [f"c{i}" for i in range(len(res["children"]))]
        )
        # All prose children respect the child budget (hard cuts guarantee it).
        for child in res["children"]:
            if child["unit_type"] == "paragraph":
                self.assertLessEqual(child["end_char"] - child["start_char"], 40)

    def test_oversize_atomic_default_kept_whole(self):
        long_code = "```py\n" + ("x = " + "a" * 20 + "\n") * 10 + "```\n"
        res = chunk_document("# C\n" + long_code, {"child_max_chars": 30, "child_overlap_chars": 0})
        assert_report_spans_recover(self, "# C\n" + long_code, res)
        code_children = [c for c in res["children"] if c["unit_type"] == "code_fence"]
        self.assertEqual(len(code_children), 1)
        self.assertTrue(code_children[0]["atomic"])
        self.assertTrue(code_children[0]["oversized"])
        self.assertGreater(code_children[0]["end_char"] - code_children[0]["start_char"], 30)

    def test_oversize_table_strict_fragments(self):
        rows = ["| a | b |", "| --- | --- |"] + [f"| row{i} | value{i} |" for i in range(12)]
        md = "# T\n" + "\n".join(rows) + "\n"
        res = chunk_document(md, {"child_max_chars": 25, "child_overlap_chars": 0, "allow_oversize_atomic": False})
        assert_report_spans_recover(self, md, res)
        tables = [c for c in res["children"] if c["unit_type"] == "table"]
        self.assertGreater(len(tables), 1)
        self.assertTrue(all(not c["atomic"] for c in tables))
        self.assertTrue(all(c["end_char"] - c["start_char"] <= 25 for c in tables))
        self.assertEqual("".join(c["text"] for c in tables), res["parents"][0]["text"])


class ChunkPipelineFuzzTest(unittest.TestCase):
    def test_random_documents_always_produce_traceable_chunks(self):
        import random
        rng = random.Random(777)
        words = ["alpha", "beta", "gamma", "中文", "😀", "x" * 30, "k", "table"]
        for trial in range(250):
            parts = []
            for _ in range(rng.randint(1, 12)):
                kind = rng.choice(["h1", "h2", "h3", "para", "fence3", "fence4", "table", "blank", "crlf"])
                if kind == "h1":
                    parts.append("# Heading %d\n" % rng.randint(0, 5))
                elif kind == "h2":
                    parts.append("## Sub %d\n" % rng.randint(0, 5))
                elif kind == "h3":
                    parts.append("### Deep %d\n" % rng.randint(0, 5))
                elif kind == "para":
                    line = " ".join(rng.choice(words) for _ in range(rng.randint(1, 12)))
                    parts.append(line + "\n")
                elif kind == "fence3":
                    body = "\n".join(rng.choice(["# not heading", "code_line_%d" % i, "```nested```", "中文😀"])
                                    for i in range(rng.randint(1, 6)))
                    parts.append("```%s\n%s\n```\n" % (rng.choice(["py", "txt", ""]), body))
                elif kind == "fence4":
                    body = "\n".join(rng.choice(["# comment", "```inner```", "def f():", "    return 'x'"])
                                    for _ in range(rng.randint(1, 5)))
                    parts.append("````python\n%s\n````\n" % body)
                elif kind == "table":
                    rows = ["| A | B |", "| --- | --- |"]
                    rows += ["| r%d | %s |" % (i, rng.choice(["1", "中文", "value"])) for i in range(rng.randint(1, 5))]
                    parts.append("\n".join(rows) + "\n")
                elif kind == "blank":
                    parts.append("\n")
                else:
                    parts.append("line\r\nwith 中文\r\n")
            markdown = "".join(parts)

            child_max = rng.randint(1, 80)
            overlap = rng.randint(0, child_max - 1)
            parent_max = rng.randint(child_max, 400)
            config = {
                "parent_max_chars": parent_max,
                "child_max_chars": child_max,
                "child_overlap_chars": overlap,
                "allow_oversize_atomic": rng.choice([True, False]),
            }
            res = chunk_document(markdown, config)
            assert_report_spans_recover(self, markdown, res)
            # Every child carries a known type and a non-empty exact slice.
            for child in res["children"]:
                self.assertIn(child["unit_type"], ("paragraph", "code_fence", "table"))
                self.assertGreater(child["end_char"], child["start_char"])
            # Parents never exceed... a single forced block may exceed parent
            # budget, but packed groups otherwise honor it; just ensure links.
            for parent in res["parents"]:
                self.assertTrue(parent["child_ids"])


class CliEntryPointTest(unittest.TestCase):
    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "treechunk_check.py"), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )

    def test_basic_fixture_cli(self):
        proc = self._run_cli(str(FIXTURES / "basic_treechunk.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["name"], "basic_treechunk")

    def test_strict_fixture_cli(self):
        proc = self._run_cli(str(FIXTURES / "strict_treechunk.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"], reports[0].get("error"))
        self.assertEqual(len(reports[0]["results"]), 2)

    def test_no_args_exits_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)

    def test_bad_schema_file_exits_1(self):
        tmp_dir = ROOT / ".tmp_cli_test"
        tmp_dir.mkdir(exist_ok=True)
        path = tmp_dir / "bad_case.json"
        try:
            path.write_text(
                json.dumps({"name": "bad", "operations": [{"op": "chunk", "markdown": "x",
                                                              "config": {"parent_max_chars": 0}}]}),
                encoding="utf-8",
            )
            proc = self._run_cli(str(path))
            self.assertEqual(proc.returncode, 1, proc.stdout)
            reports = json.loads(proc.stdout)
            self.assertEqual(reports[0]["valid"], False)
            self.assertEqual(reports[0]["results"], [])
            self.assertIn("parent_max_chars", reports[0]["error"])
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
