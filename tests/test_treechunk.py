import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from treechunk import (  # noqa: E402
    ChunkSchemaError,
    chunk_document,
    evaluate_case,
    line_boundary_fragments,
    parse_document,
    word_aligned_windows,
)
import treechunk_check  # noqa: E402

FIXTURES = REPO_ROOT / "fixtures"

STRICT_CASE = json.loads((FIXTURES / "strict_treechunk.json").read_text(encoding="utf-8"))
BASIC_CASE = json.loads((FIXTURES / "basic_treechunk.json").read_text(encoding="utf-8"))

STRICT_MD_0 = STRICT_CASE["operations"][0]["markdown"]
STRICT_CFG_0 = STRICT_CASE["operations"][0]["config"]
STRICT_MD_1 = STRICT_CASE["operations"][1]["markdown"]
STRICT_CFG_1 = STRICT_CASE["operations"][1]["config"]


def assert_offsets_recover(testcase, doc, items):
    """Every parent/child span must recover its text via chars and UTF-8 bytes."""
    raw_bytes = doc.encode("utf-8")
    for item in items:
        cs, ce = item["start_char"], item["end_char"]
        sb, eb = item["start_byte"], item["end_byte"]
        testcase.assertEqual(doc[cs:ce], item["text"], msg=f"char slice mismatch for {item['id']}")
        testcase.assertEqual(len(doc[:cs].encode("utf-8")), sb, msg=f"start_byte mismatch for {item['id']}")
        testcase.assertEqual(len(doc[:ce].encode("utf-8")), eb, msg=f"end_byte mismatch for {item['id']}")
        testcase.assertEqual(
            raw_bytes[sb:eb].decode("utf-8"), item["text"],
            msg=f"byte slice mismatch for {item['id']}",
        )


class BasicTreeChunkTest(unittest.TestCase):
    def test_single_section(self):
        md = "# Intro\nHello RAG world.\n"
        res = chunk_document(md)
        self.assertEqual(len(res["parents"]), 1)
        self.assertEqual(res["parents"][0]["heading_path"], ["Intro"])
        self.assertEqual(res["children"][0]["text"], "Hello RAG world.")

    def test_empty_doc(self):
        res = chunk_document("")
        self.assertEqual(res["parents"], [])
        self.assertEqual(res["children"], [])
        self.assertEqual(res["doc_chars"], 0)
        self.assertEqual(res["doc_bytes"], 0)


class FenceAndOutlineParserTest(unittest.TestCase):
    def test_four_backtick_fence_protects_hash_comment_and_nested_fence(self):
        doc, blocks = parse_document(STRICT_MD_0)
        self.assertEqual(len(doc), 270)
        self.assertEqual(len(doc.encode("utf-8")), 291)

        kinds = [(b["unit_type"], b["heading_path"]) for b in blocks]
        self.assertEqual(kinds[0], ("paragraph", []))
        self.assertEqual(kinds[1], ("code_fence", ["Guide", "Auth"]))
        self.assertEqual(kinds[2], ("table", ["Guide", "Auth"]))
        self.assertEqual(kinds[3], ("paragraph", ["Guide", "Auth", "Tokens"]))

        code = blocks[1]
        self.assertEqual(code["start_char"], 25)
        self.assertEqual(code["end_char"], 99)
        self.assertTrue(code["text"].startswith("````python\n"))
        self.assertTrue(code["text"].endswith("\n````"))
        # The '#' comment and the shorter nested fence stay inside the block.
        self.assertIn("# not a heading\n", code["text"])
        self.assertIn("```nested```\n", code["text"])
        self.assertEqual(doc[25:99], code["text"])

        # The code-comment line must never become an outline heading.
        paths = [tuple(b["heading_path"]) for b in blocks]
        self.assertNotIn(("not a heading",), paths)
        self.assertIn(("Guide", "Auth"), paths)
        self.assertIn(("Guide", "Auth", "Tokens"), paths)

    def test_table_block_spans_header_separator_and_rows(self):
        _doc, blocks = parse_document(STRICT_MD_0)
        table = next(b for b in blocks if b["unit_type"] == "table")
        self.assertEqual(table["start_char"], 101)
        self.assertEqual(table["end_char"], 162)
        self.assertEqual(table["text"],
                         "| Key | Val |\n| --- | --- |\n| timeout | 30s |\n| retries | 3 |")

    def test_atx_levels_and_breadcrumb_stack(self):
        md = "# A\nintro A\n## B\nbody B\n### C\nbody C\n## D\nbody D\n"
        doc, blocks = parse_document(md)
        self.assertEqual([b["heading_path"] for b in blocks],
                         [["A"], ["A", "B"], ["A", "B", "C"], ["A", "D"]])
        # '#' without whitespace after hashes is not an ATX heading.
        doc2, blocks2 = parse_document("#NotAHeading\nplain\n")
        self.assertEqual(len(blocks2), 1)
        self.assertEqual(blocks2[0]["heading_path"], [])
        self.assertEqual(blocks2[0]["text"], "#NotAHeading\nplain")

    def test_tilde_fence_and_unclosed_fence(self):
        md = "## T\n~~~\n# comment\n```inner```\n~~~\nafter\n"
        _doc, blocks = parse_document(md)
        fences = [b for b in blocks if b["unit_type"] == "code_fence"]
        self.assertEqual(len(fences), 1)
        self.assertIn("# comment", fences[0]["text"])
        self.assertIn("```inner```", fences[0]["text"])
        self.assertEqual(fences[0]["heading_path"], ["T"])
        # Unclosed fence runs to EOF and is still atomic.
        doc2, blocks2 = parse_document("# U\n```python\nprint(1)\n")
        f = [b for b in blocks2 if b["unit_type"] == "code_fence"]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["text"], "```python\nprint(1)")
        self.assertEqual(doc2[f[0]["start_char"]:f[0]["end_char"]], f[0]["text"])

    def test_crlf_and_cr_normalization_offsets(self):
        raw = "# H\r\n中文😀\r\n```py\r\n# x\r\n```\r\n"
        doc, blocks = parse_document(raw)
        self.assertNotIn("\r", doc)
        self.assertEqual(doc.count("\n"), raw.count("\r\n"))
        for b in blocks:
            self.assertEqual(doc[b["start_char"]:b["end_char"]], b["text"])
        res = chunk_document(raw)
        self.assertEqual(res["doc_chars"], len(doc))
        assert_offsets_recover(self, doc, res["parents"] + res["children"])


class OffsetAndMultibyteTest(unittest.TestCase):
    def test_multibyte_char_and_utf8_byte_offsets(self):
        md = "# T\n中文😀\n"
        res = chunk_document(md)
        self.assertEqual(res["doc_chars"], len(md.replace("\n", "\n")))  # already LF
        self.assertEqual(res["doc_bytes"], len(md.encode("utf-8")))
        child = res["children"][0]
        # "# T\n" is 4 chars / 4 bytes; "中文😀" is 3 chars but 3+3+4=10 bytes.
        self.assertEqual(child["text"], "中文😀")
        self.assertEqual((child["start_char"], child["end_char"]), (4, 7))
        self.assertEqual((child["start_byte"], child["end_byte"]), (4, 14))
        assert_offsets_recover(self, md, res["parents"] + res["children"])

    def test_strict_fixture_offsets_recover_with_emoji_in_code(self):
        report = evaluate_case(STRICT_CASE, default_name="strict")
        self.assertTrue(report["valid"], report.get("error"))
        res0 = report["results"][0]
        doc = STRICT_MD_0
        assert_offsets_recover(self, doc, res0["parents"] + res0["children"])

        code = res0["children"][1]
        self.assertEqual(code["unit_type"], "code_fence")
        self.assertEqual(code["start_char"], 25)
        self.assertEqual(code["end_char"], 99)
        self.assertEqual((code["start_byte"], code["end_byte"]), (39, 120))
        # The emoji line sits at chars 78..94; the 😀 code point is at char 92.
        self.assertEqual(doc[92], "😀")
        emoji_byte = len(doc[:92].encode("utf-8"))
        self.assertEqual(doc.encode("utf-8")[emoji_byte:emoji_byte + 4].decode(), "😀")

    def test_all_spans_recover_for_generated_mixed_documents(self):
        docs = [
            "短文本\n",
            "# 标题\n这是一段包含中文与 English 的段落，含标点。\n\n## 子节\n"
            "```python\n# 注释\nx = '中文😀'\n```\n\n| A | B |\n| - | - |\n| 1 | 2 |\n",
            "a" * 1000 + "\n",
            "# H\n" + "word " * 200 + "\n",
            "```\n" + "行\n" * 50 + "```\n",
        ]
        configs = [
            None,
            {"parent_max_chars": 120, "child_max_chars": 30, "child_overlap_chars": 5},
            {"parent_max_chars": 50, "child_max_chars": 12, "child_overlap_chars": 3},
            {"parent_max_chars": 800, "child_max_chars": 250, "child_overlap_chars": 40},
            {"parent_max_chars": 60, "child_max_chars": 20, "child_overlap_chars": 0},
        ]
        for md, cfg in zip(docs, configs):
            res = chunk_document(md, cfg)
            doc = md.replace("\r\n", "\n").replace("\r", "\n")
            assert_offsets_recover(self, doc, res["parents"] + res["children"])
            # IDs are dense and ordered; every child belongs to a parent that
            # contains its span.
            self.assertEqual([p["id"] for p in res["parents"]],
                             [f"p{i}" for i in range(len(res["parents"]))])
            self.assertEqual([c["id"] for c in res["children"]],
                             [f"c{i}" for i in range(len(res["children"]))])
            by_id = {p["id"]: p for p in res["parents"]}
            for c in res["children"]:
                p = by_id[c["parent_id"]]
                self.assertIn(c["id"], p["child_ids"])
                self.assertLessEqual(p["start_char"], c["start_char"])
                self.assertGreaterEqual(p["end_char"], c["end_char"])
            flat = [cid for p in res["parents"] for cid in p["child_ids"]]
            self.assertEqual(flat, [c["id"] for c in res["children"]])

    def test_seeded_fuzz_offsets_bounds_and_ids(self):
        import random
        rnd = random.Random(20261207)
        fence_char = "`"
        titles = ["Guide", "Auth", "Tokens", "标题", "章节"]

        def random_doc():
            parts = []
            for _ in range(rnd.randint(1, 14)):
                kind = rnd.randint(0, 4)
                if kind == 0:
                    parts.append("#" * rnd.randint(1, 6) + " " + rnd.choice(titles) + "\n")
                elif kind == 1:
                    run = rnd.choice([3, 4, 5])
                    fence = fence_char * run
                    parts.append(fence + rnd.choice(["python", "txt", "py", ""]) + "\n")
                    for _ in range(rnd.randint(0, 5)):
                        line = rnd.choice([
                            "# comment",
                            fence_char * 3 + "inner" + fence_char * 3,
                            "def f():",
                            "    return '中文😀'",
                            "line_" + "a" * rnd.randint(1, 40),
                            "普通中文内容",
                        ])
                        parts.append(line + "\n")
                    parts.append(fence + "\n")
                elif kind == 2:
                    parts.append("| K | V |\n| --- | --- |\n")
                    for _ in range(rnd.randint(1, 6)):
                        parts.append(f"| r{rnd.randint(0, 999)} | {rnd.randint(0, 99)} |\n")
                elif kind == 3:
                    parts.append(rnd.choice([
                        "alpha beta gamma delta ",
                        "中文段落内容与 English 混合 ",
                        "word " * rnd.randint(1, 50),
                        "x" * rnd.randint(1, 90),
                        "alpha beta gamma delta epsilon zeta eta ",
                    ]) + "\n")
                else:
                    parts.append("\n")
            md = "".join(parts)
            if rnd.random() < 0.35:
                md = md.replace("\n", "\r\n")
            return md

        for _ in range(120):
            md = random_doc()
            parent_max = rnd.choice([1, 5, 10, 30, 60, 120, 800])
            child_max = min(rnd.choice([1, 3, 10, 20, 60, 250]), parent_max)
            overlap = rnd.randint(0, child_max - 1)
            cfg = {
                "parent_max_chars": parent_max,
                "child_max_chars": child_max,
                "child_overlap_chars": overlap,
                "allow_oversize_atomic": rnd.choice([True, False]),
            }
            res = chunk_document(md, cfg)
            doc = md.replace("\r\n", "\n").replace("\r", "\n")
            raw = doc.encode("utf-8")
            assert_offsets_recover(self, doc, res["parents"] + res["children"])
            for c in res["children"]:
                if c["unit_type"] == "paragraph":
                    self.assertLessEqual(len(c["text"]), child_max)
                if c["oversized"]:
                    self.assertGreater(len(c["text"]), child_max)
            self.assertEqual([p["id"] for p in res["parents"]],
                             [f"p{i}" for i in range(len(res["parents"]))])
            self.assertEqual([c["id"] for c in res["children"]],
                             [f"c{i}" for i in range(len(res["children"]))])


class StrictFixtureStructureTest(unittest.TestCase):
    def test_first_operation_tree_and_atomic_oversize(self):
        report = evaluate_case(STRICT_CASE)
        self.assertTrue(report["valid"], report.get("error"))
        res = report["results"][0]
        self.assertEqual((res["doc_chars"], res["doc_bytes"]), (270, 291))
        self.assertEqual([p["id"] for p in res["parents"]], ["p0", "p1", "p2"])
        self.assertEqual([p["heading_path"] for p in res["parents"]],
                         [[], ["Guide", "Auth"], ["Guide", "Auth", "Tokens"]])

        p0, p1, p2 = res["parents"]
        self.assertEqual(p0["child_ids"], ["c0"])
        self.assertEqual(p1["child_ids"], ["c1", "c2"])
        self.assertEqual(p2["child_ids"], ["c3", "c4"])

        c0, c1, c2, c3, c4 = res["children"]
        self.assertEqual((c0["unit_type"], c0["atomic"], c0["oversized"]),
                         ("paragraph", False, False))
        self.assertEqual((c1["unit_type"], c1["atomic"], c1["oversized"]),
                         ("code_fence", True, True))   # 74 > child_max 60
        self.assertEqual((c2["unit_type"], c2["atomic"], c2["oversized"]),
                         ("table", True, True))        # 61 > child_max 60
        self.assertEqual(c1["parent_id"], "p1")
        self.assertEqual(c2["parent_id"], "p1")
        self.assertEqual([c3["unit_type"], c4["unit_type"]], ["paragraph", "paragraph"])
        self.assertEqual(c3["parent_id"], "p2")
        self.assertEqual(c4["parent_id"], "p2")

        # Word-aligned windows for the 94-char prose line (max 60, overlap 15).
        self.assertEqual((c3["start_char"], c3["end_char"]), (175, 231))
        self.assertEqual(c3["text"],
                         "alpha beta gamma delta epsilon zeta eta theta iota kappa")
        self.assertEqual((c4["start_char"], c4["end_char"]), (215, 269))
        self.assertEqual(c4["text"],
                         "theta iota kappa lambda mu nu xi omicron pi rho sigma.")
        # The overlap is a complete word-aligned tail/head shared region.
        overlap = set(range(c4["start_char"], c3["end_char"]))
        self.assertTrue(overlap)
        shared = STRICT_MD_0[c4["start_char"]:c3["end_char"]]
        self.assertEqual(shared, "theta iota kappa")
        self.assertEqual(len(shared), 16)
        # Window lengths respect the child budget.
        self.assertLessEqual(len(c3["text"]), STRICT_CFG_0["child_max_chars"])
        self.assertLessEqual(len(c4["text"]), STRICT_CFG_0["child_max_chars"])

    def test_second_operation_strict_policy_splits_oversize_code_at_lines(self):
        res = chunk_document(STRICT_MD_1, STRICT_CFG_1)
        self.assertEqual(len(res["parents"]), 1)
        p0 = res["parents"][0]
        self.assertEqual(p0["heading_path"], ["Code"])
        self.assertEqual(p0["text"],
                         "```txt\nline_one_aaaaaaaaaa\nline_two_bbbbbbbbbb\n"
                         "line_three_cccccccc\n```")
        self.assertEqual(p0["child_ids"], ["c0", "c1", "c2"])
        children = res["children"]
        self.assertEqual([c["unit_type"] for c in children],
                         ["code_fence", "code_fence", "code_fence"])
        self.assertEqual([c["atomic"] for c in children], [False, False, False])
        self.assertEqual([c["oversized"] for c in children], [False, False, False])
        self.assertEqual([c["text"] for c in children], [
            "```txt\nline_one_aaaaaaaaaa",
            "line_two_bbbbbbbbbb",
            "line_three_cccccccc\n```",
        ])
        for c in children:
            self.assertLessEqual(len(c["text"]), STRICT_CFG_1["child_max_chars"])
        assert_offsets_recover(self, STRICT_MD_1, res["parents"] + res["children"])


class WordWindowTest(unittest.TestCase):
    def test_short_text_single_window(self):
        self.assertEqual(word_aligned_windows("hello", 250, 40), [(0, 5)])
        self.assertEqual(word_aligned_windows("", 10, 2), [])

    def test_word_aligned_overlap_intervals(self):
        text = ("alpha beta gamma delta epsilon zeta eta theta iota kappa "
                "lambda mu nu xi omicron pi rho sigma.")
        windows = word_aligned_windows(text, 60, 15)
        self.assertEqual(windows, [(0, 56), (40, 94)])
        for rs, re_ in windows:
            self.assertLessEqual(re_ - rs, 60)
        self.assertLess(windows[1][0], windows[0][1])  # overlapping

    def test_windows_never_exceed_max_and_advance(self):
        text = ("the quick brown fox jumps over the lazy dog. " * 10).strip()
        for overlap in (0, 1, 10, 49):
            windows = word_aligned_windows(text, 50, overlap)
            self.assertGreater(len(windows), 1)
            for idx, (s, e) in enumerate(windows):
                self.assertLessEqual(e - s, 50)
                self.assertGreater(e, s)
                if idx > 0:
                    self.assertGreater(s, windows[idx - 1][0])  # monotonic start
            # Windows overlap (overlap>0) or are adjacent with at most the
            # separator whitespace between them (overlap=0).
            for (s1, e1), (s2, _e2) in zip(windows, windows[1:]):
                self.assertLessEqual(s2, e1 + 1)

    def test_no_whitespace_falls_back_to_hard_cuts(self):
        text = "中" * 100
        windows = word_aligned_windows(text, 30, 5)
        self.assertEqual([e - s for s, e in windows], [30, 30, 30, 10])
        reconstructed = "".join(text[s:e] for s, e in windows)
        # Hard cuts are disjoint and cover the whole run.
        self.assertEqual(reconstructed, text)

    def test_line_boundary_fragments_keep_lines_intact(self):
        text = "```txt\nline_one_aaaaaaaaaa\nline_two_bbbbbbbbbb\n```"
        frags = line_boundary_fragments(text, 30)
        pieces = [text[s:e] for s, e in frags]
        self.assertEqual(pieces, [
            "```txt\nline_one_aaaaaaaaaa",
            "line_two_bbbbbbbbbb\n```",
        ])
        # A single over-long line is returned whole (caller marks oversized);
        # boundaries never fall inside a physical line.
        text2 = "a\n" + "y" * 100 + "\nb"
        frags2 = line_boundary_fragments(text2, 20)
        pieces2 = [text2[s:e] for s, e in frags2]
        # The 100-char line survives as one intact fragment.
        self.assertIn("y" * 100, pieces2)
        for piece in pieces2:
            self.assertTrue(all(len(line) <= 100 for line in piece.split("\n")))

    def test_word_aligned_segments_bound_parent_size(self):
        from treechunk.chunker import word_aligned_segments
        text = ("word " * 100).rstrip()  # 499 chars, space-separated
        segs = word_aligned_segments(text, 120)
        self.assertGreater(len(segs), 1)
        for s, e in segs:
            self.assertLessEqual(e - s, 120)
            self.assertEqual(text[s:e].strip(), text[s:e])
        # Segments are disjoint and advance.
        for (s1, e1), (s2, _e2) in zip(segs, segs[1:]):
            self.assertLess(e1, s2 + 1)  # at most the separator gap


class AtomicPolicyAndBoundsTest(unittest.TestCase):
    def test_default_allows_oversize_atomic_whole(self):
        md = "# C\n```py\n" + "x" * 120 + "\n```\n"
        res = chunk_document(md, {"child_max_chars": 30, "child_overlap_chars": 0})
        code_children = [c for c in res["children"] if c["unit_type"] == "code_fence"]
        self.assertEqual(len(code_children), 1)
        c = code_children[0]
        self.assertTrue(c["atomic"])
        self.assertTrue(c["oversized"])
        self.assertEqual(c["text"], "```py\n" + "x" * 120 + "\n```")
        self.assertEqual(len(c["text"]), 130)
        assert_offsets_recover(self, md, [c])

    def test_strict_policy_splits_long_single_line_as_oversized_fragment(self):
        md = "# C\n```py\n" + "y" * 100 + "\n```\n"
        res = chunk_document(md, {
            "parent_max_chars": 200, "child_max_chars": 30,
            "child_overlap_chars": 0, "allow_oversize_atomic": False,
        })
        code_children = [c for c in res["children"] if c["unit_type"] == "code_fence"]
        # Opening fence packs with the long line? The long line alone is 100
        # chars and cannot join the 7-char opener within 30, so it is its own
        # oversized fragment; opener and closing fence pack together.
        oversized = [c for c in code_children if c["oversized"]]
        self.assertEqual(len(oversized), 1)
        self.assertEqual(oversized[0]["text"], "y" * 100)
        for c in code_children:
            assert_offsets_recover(self, md, [c])

    def test_small_table_is_one_atomic_child(self):
        md = "# T\n| A | B |\n| --- | --- |\n| 1 | 2 |\n"
        res = chunk_document(md)
        tables = [c for c in res["children"] if c["unit_type"] == "table"]
        self.assertEqual(len(tables), 1)
        self.assertTrue(tables[0]["atomic"])
        self.assertFalse(tables[0]["oversized"])

    def test_parent_packing_respects_parent_max(self):
        md = "# S\n" + ("word " * 100) + "\n"
        res = chunk_document(md, {"parent_max_chars": 120, "child_max_chars": 40,
                                  "child_overlap_chars": 5})
        self.assertGreater(len(res["parents"]), 1)
        for p in res["parents"]:
            self.assertLessEqual(len(p["text"]), 120)
            self.assertEqual(p["heading_path"], ["S"])
            assert_offsets_recover(self, md, [p])
        # Every parent still carries bounded, overlapping word windows.
        for c in res["children"]:
            self.assertLessEqual(len(c["text"]), 40)
            self.assertEqual(c["heading_path"], ["S"])


class ConfigSchemaTest(unittest.TestCase):
    def _expect_invalid(self, config, markdown="# H\nbody\n"):
        with self.assertRaises(ChunkSchemaError):
            chunk_document(markdown, config)

    def test_valid_defaults(self):
        res = chunk_document("# H\nbody\n")
        self.assertTrue(res["parents"])

    def test_child_must_be_le_parent(self):
        self._expect_invalid({"parent_max_chars": 10, "child_max_chars": 20})

    def test_overlap_must_be_lt_child(self):
        self._expect_invalid({"child_max_chars": 10, "child_overlap_chars": 10})
        self._expect_invalid({"child_max_chars": 10, "child_overlap_chars": 11})

    def test_bounds_must_be_positive(self):
        self._expect_invalid({"parent_max_chars": 0})
        self._expect_invalid({"child_max_chars": -1})
        self._expect_invalid({"child_overlap_chars": -1})

    def test_bool_not_accepted_as_int(self):
        self._expect_invalid({"parent_max_chars": True})
        self._expect_invalid({"child_max_chars": False})
        self._expect_invalid({"child_overlap_chars": True})

    def test_bool_config_must_be_bool(self):
        self._expect_invalid({"allow_oversize_atomic": "true"})
        self._expect_invalid({"allow_oversize_atomic": 1})

    def test_unknown_key_and_bad_config_type(self):
        self._expect_invalid({"child_max_chars": 10, "bogus": 1})
        self._expect_invalid([])
        self._expect_invalid("nope")

    def test_markdown_must_be_string(self):
        with self.assertRaises(ChunkSchemaError):
            chunk_document(None)
        with self.assertRaises(ChunkSchemaError):
            chunk_document(123)

    def test_evaluate_case_reports_schema_violations(self):
        bad_cases = [
            [],
            {"name": "x"},
            {"operations": "nope"},
            {"operations": [{"op": "other"}]},
            {"operations": [{"op": "chunk"}]},  # missing markdown
            {"operations": [{"op": "chunk", "markdown": 123}]},
            {"operations": [{"op": "chunk", "markdown": "x", "config": []}]},
            {"operations": [{"op": "chunk", "markdown": "x",
                             "config": {"child_max_chars": 99, "parent_max_chars": 1}}]},
            {"operations": [{"op": "chunk", "markdown": "x",
                             "config": {"unknown": True}}]},
        ]
        for case in bad_cases:
            report = evaluate_case(case, default_name="bad")
            self.assertFalse(report["valid"], msg=f"expected invalid for {case!r}")
            self.assertIsInstance(report["error"], str)
            self.assertTrue(report["error"])
            self.assertEqual(report["results"], [])

    def test_evaluate_case_valid_fixtures(self):
        for case in (BASIC_CASE, STRICT_CASE):
            report = evaluate_case(case)
            self.assertTrue(report["valid"], report.get("error"))
            self.assertIsNone(report["error"])
            self.assertEqual(len(report["results"]), len(case["operations"]))


class CliEntryTest(unittest.TestCase):
    def test_check_script_exits_zero_and_emits_reports(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = treechunk_check.main([str(FIXTURES / "strict_treechunk.json")])
        self.assertEqual(code, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["name"], "strict_treechunk")
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["results"]), 2)

    def test_check_script_no_args_returns_2(self):
        self.assertEqual(treechunk_check.main([]), 2)

    def test_check_script_bad_case_exits_1(self):
        bad_path = REPO_ROOT / "_tmp_bad_case.json"
        try:
            bad_path.write_text(
                json.dumps({"name": "broken", "operations": [{"op": "chunk", "markdown": 1}]}),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = treechunk_check.main([str(bad_path)])
            self.assertEqual(code, 1)
            reports = json.loads(buf.getvalue())
            self.assertEqual(len(reports), 1)
            self.assertFalse(reports[0]["valid"])
        finally:
            bad_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()

