import unittest
from pathlib import Path

from cmarkrag import ChunkError, chunk_markdown, parse_blocks

ROOT = Path(__file__).resolve().parent.parent


def roundtrip(raw, rep):
    """Every reported span must slice the *original* bytes back to its text."""
    for blk in rep["blocks"]:
        assert raw[blk["byte_start"]:blk["byte_end"]].decode("utf-8") == blk["text"]
    for ch in rep["chunks"]:
        assert raw[ch["byte_start"]:ch["byte_end"]].decode("utf-8") == ch["text"]
        assert ch["byte_len"] == ch["byte_end"] - ch["byte_start"]


class BasicChunkerTests(unittest.TestCase):
    def test_basic_ascii_notes_fixture(self):
        raw = (ROOT / "fixtures" / "basic_notes.md").read_bytes()
        rep = chunk_markdown(raw, max_bytes=256)
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["heading_count"], 2)
        self.assertEqual(rep["chunks"][0]["heading_path"], ["Overview"])
        roundtrip(raw, rep)

    def test_simple_table_cells(self):
        raw = b"# Spec\n\n| key | val |\n| --- | --- |\n| alpha | 1 |\n"
        rep = chunk_markdown(raw, max_bytes=256)
        tbl = [b for b in rep["blocks"] if b["type"] == "table"][0]["table"]
        self.assertEqual(tbl["headers"], ["key", "val"])
        self.assertEqual(tbl["rows"], [["alpha", "1"]])
        roundtrip(raw, rep)


class OffsetAndEncodingTests(unittest.TestCase):
    def test_crlf_and_multibyte_offsets_roundtrip(self):
        raw = "# 标题\r\n\r\n正文 中文 content。\r\n".encode("utf-8")
        rep = chunk_markdown(raw)
        roundtrip(raw, rep)
        heading = rep["blocks"][0]
        self.assertEqual(heading["type"], "heading")
        self.assertEqual(heading["title"], "标题")
        # byte_start/byte_end count UTF-8 bytes, not characters
        self.assertEqual(raw[heading["byte_start"]:heading["byte_end"]], "# 标题".encode("utf-8"))
        para = rep["blocks"][1]
        self.assertEqual(para["text"], "正文 中文 content。")

    def test_cr_only_line_endings(self):
        raw = b"# H\rpara\r"
        rep = chunk_markdown(raw)
        roundtrip(raw, rep)
        self.assertEqual([b["type"] for b in rep["blocks"]], ["heading", "paragraph"])
        self.assertEqual(rep["blocks"][1]["text"], "para")

    def test_lf_line_endings_unchanged(self):
        raw = b"# H\n\nbody\n"
        rep = chunk_markdown(raw)
        roundtrip(raw, rep)
        self.assertEqual(rep["blocks"][0]["text"], "# H")
        self.assertEqual(rep["blocks"][1]["text"], "body")

    def test_invalid_utf8_raises(self):
        with self.assertRaises(ChunkError):
            parse_blocks(b"# ok\n\xff\xfe bad")
        with self.assertRaises(ChunkError):
            chunk_markdown(b"\xff")

    def test_non_bytes_input_raises(self):
        with self.assertRaises(ChunkError):
            parse_blocks("# heading")

    def test_max_bytes_validation(self):
        for bad in (0, -1, 1.5, True, False, "8"):
            with self.assertRaises(ChunkError):
                chunk_markdown(b"# x\n", max_bytes=bad)


class AtxHeadingTests(unittest.TestCase):
    def test_closing_hashes_stripped_only_after_whitespace(self):
        cases = [
            ("# foo", "foo", 1),
            ("## bar ##", "bar", 2),
            ("### baz  ###  ", "baz", 3),
            ("# foo \\##", "foo \\#", 1),    # escaped \#: only the unescaped # closes
            ("#foo#", "foo#", 1),            # no space after opening #... -> content
            ("# foo#", "foo#", 1),           # trailing # not preceded by space
        ]
        raw = ("\n\n".join(src for src, _t, _l in cases) + "\n").encode("utf-8")
        rep = chunk_markdown(raw)
        heads = [b for b in rep["blocks"] if b["type"] == "heading"]
        for blk, (src, title, level) in zip(heads, cases):
            self.assertEqual(blk["title"], title, src)
            self.assertEqual(blk["level"], level, src)

    def test_seven_hashes_are_not_heading(self):
        rep = chunk_markdown(b"####### not a heading\n")
        self.assertEqual(rep["blocks"][0]["type"], "paragraph")

    def test_four_space_indented_hash_is_not_heading(self):
        rep = chunk_markdown(b"    # not heading\n")
        self.assertEqual(rep["blocks"][0]["type"], "indented_code")

    def test_heading_path_hierarchy(self):
        raw = b"# A\n## B\n### C\n## D\ntext\n"
        rep = chunk_markdown(raw)
        paths = [b["heading_path"] for b in rep["blocks"]]
        self.assertEqual(paths[0], ["A"])
        self.assertEqual(paths[1], ["A", "B"])
        self.assertEqual(paths[2], ["A", "B", "C"])
        self.assertEqual(paths[3], ["A", "D"])
        self.assertEqual(paths[4], ["A", "D"])


class FencedCodeTests(unittest.TestCase):
    def test_hash_inside_fence_is_not_heading(self):
        raw = b"```py\n# comment\nx = 1\n```\n"
        rep = chunk_markdown(raw)
        self.assertEqual(rep["heading_count"], 0)
        blk = rep["blocks"][0]
        self.assertEqual(blk["type"], "fenced_code")
        self.assertEqual(blk["language"], "py")
        self.assertIn("# comment", blk["text"])
        roundtrip(raw, rep)

    def test_nested_backtick_fences(self):
        raw = b"````python\ndef f():\n    return \"``` | x |\"\n````\n"
        rep = chunk_markdown(raw)
        self.assertEqual(len(rep["blocks"]), 1)
        blk = rep["blocks"][0]
        self.assertEqual(blk["type"], "fenced_code")
        self.assertEqual(blk["language"], "python")
        # the inner triple-backtick line must not close the quadruple fence
        self.assertTrue(blk["text"].endswith("````"))

    def test_tilde_fence_and_short_close(self):
        raw = b"~~~\ncode\n```\nstill code\n~~~\n"
        rep = chunk_markdown(raw)
        self.assertEqual(len(rep["blocks"]), 1)
        self.assertEqual(rep["blocks"][0]["type"], "fenced_code")
        self.assertIn("still code", rep["blocks"][0]["text"])

    def test_unclosed_fence_runs_to_eof(self):
        raw = b"```\nline one\nline two"
        rep = chunk_markdown(raw)
        self.assertEqual(len(rep["blocks"]), 1)
        blk = rep["blocks"][0]
        self.assertEqual(blk["type"], "fenced_code")
        self.assertEqual(blk["byte_end"], len(raw))

    def test_backtick_info_string_cannot_contain_backtick(self):
        # An opener whose info string contains a backtick is invalid; with no
        # later fence it must be treated as an ordinary paragraph, not a fence.
        rep = chunk_markdown(b"``` foo `bar`\ncode\n")
        self.assertNotIn("fenced_code", [b["type"] for b in rep["blocks"]])
        self.assertEqual(rep["blocks"][0]["type"], "paragraph")

    def test_closing_fence_requires_only_trailing_spaces(self):
        raw = b"```\ncode\n```  \n``` extra\nnot a close\n```\n"
        rep = chunk_markdown(raw)
        fences = [b for b in rep["blocks"] if b["type"] == "fenced_code"]
        self.assertEqual(len(fences), 2)

    def test_indented_fence_opener_up_to_three_spaces(self):
        rep = chunk_markdown(b"   ```\ncode\n   ```\n")
        self.assertEqual(rep["blocks"][0]["type"], "fenced_code")
        rep2 = chunk_markdown(b"    ```\ncode\n```\n")
        self.assertEqual(rep2["blocks"][0]["type"], "indented_code")


class IndentedCodeTests(unittest.TestCase):
    def test_four_space_indented_block(self):
        raw = b"    # indented code block\n    x = 1\n"
        rep = chunk_markdown(raw)
        blk = rep["blocks"][0]
        self.assertEqual(blk["type"], "indented_code")
        self.assertIn("# indented code block", blk["text"])
        roundtrip(raw, rep)

    def test_indented_code_after_blank_line(self):
        raw = b"para one\n\n    code line\n"
        rep = chunk_markdown(raw)
        types = [b["type"] for b in rep["blocks"]]
        self.assertEqual(types, ["paragraph", "indented_code"])

    def test_indented_code_cannot_interrupt_paragraph(self):
        raw = b"para one\n    lazy continuation\n"
        rep = chunk_markdown(raw)
        self.assertEqual(len(rep["blocks"]), 1)
        self.assertEqual(rep["blocks"][0]["type"], "paragraph")

    def test_blank_lines_inside_indented_code(self):
        raw = b"    line one\n\n    line two\n"
        rep = chunk_markdown(raw)
        self.assertEqual(len(rep["blocks"]), 1)
        self.assertEqual(rep["blocks"][0]["type"], "indented_code")


class TableTests(unittest.TestCase):
    def _table(self, raw):
        rep = chunk_markdown(raw)
        return [b for b in rep["blocks"] if b["type"] == "table"][0]["table"]

    def test_alignments(self):
        tbl = self._table(b"| a | b | c | d |\n| :-- | :-: | --: | -- |\n| 1 | 2 | 3 | 4 |\n")
        self.assertEqual(tbl["alignments"], ["left", "center", "right", "none"])

    def test_escaped_pipe_and_backslash_rules(self):
        # \|  -> literal pipe, cell is not split
        tbl_even = self._table(b"| a | b |\n| --- | --- |\n| x \\| y | ok |\n")
        self.assertEqual(tbl_even["rows"][0], ["x | y", "ok"])
        # \\| -> the two backslashes stay and the pipe splits the row
        tbl_split = self._table(b"| a | b |\n| --- | --- |\n| z \\\\| w |\n")
        self.assertEqual(tbl_split["rows"][0], ["z \\\\", "w"])
        # \\\| -> one backslash remains and the pipe becomes a literal |
        tbl_odd = self._table(b"| a | b |\n| --- | --- |\n| p \\\\\\| q | r |\n")
        self.assertEqual(tbl_odd["rows"][0], ["p \\\\| q", "r"])

    def test_pipe_inside_inline_code_span(self):
        tbl = self._table(b"| expr | v |\n| --- | --- |\n| `a|b` | 1 |\n")
        self.assertEqual(tbl["rows"][0], ["`a|b`", "1"])

    def test_rows_padded_and_truncated(self):
        tbl = self._table(
            b"| h1 | h2 | h3 |\n| --- | --- | --- |\n"
            b"| short |\n| a | b | c | d |\n"
        )
        self.assertEqual(tbl["rows"][0], ["short", "", ""])
        self.assertEqual(tbl["rows"][1], ["a", "b", "c"])

    def test_mismatched_columns_is_not_table(self):
        rep = chunk_markdown(b"| a | b |\n| --- |\n| 1 | 2 |\n")
        self.assertNotIn("table", [b["type"] for b in rep["blocks"]])

    def test_invalid_delimiter_is_not_table(self):
        rep = chunk_markdown(b"| a | b |\n| --- | x |\n| 1 | 2 |\n")
        self.assertNotIn("table", [b["type"] for b in rep["blocks"]])

    def test_table_interrupts_paragraph(self):
        rep = chunk_markdown(b"intro text\n| a | b |\n| --- | --- |\n| 1 | 2 |\n")
        types = [b["type"] for b in rep["blocks"]]
        self.assertEqual(types, ["paragraph", "table"])

    def test_table_stops_at_non_pipe_line(self):
        tbl = self._table(
            b"| a | b |\n| --- | --- |\n| 1 | 2 |\nno pipes here\n"
        )
        self.assertEqual(tbl["rows"], [["1", "2"]])


class ChunkingTests(unittest.TestCase):
    def test_heading_starts_new_chunk(self):
        raw = b"# A\ntext a\n# B\ntext b\n"
        rep = chunk_markdown(raw, max_bytes=256)
        self.assertEqual(len(rep["chunks"]), 2)
        self.assertEqual(rep["chunks"][0]["heading_path"], ["A"])
        self.assertEqual(rep["chunks"][1]["heading_path"], ["B"])

    def test_blocks_merge_under_max_bytes(self):
        raw = b"# A\na\nb\n"
        rep = chunk_markdown(raw, max_bytes=256)
        self.assertEqual(len(rep["chunks"]), 1)
        self.assertEqual(rep["chunks"][0]["block_types"], ["heading", "paragraph"])

    def test_oversized_single_block_is_never_split(self):
        big = b"x" * 400
        rep = chunk_markdown(b"# H\n\n" + big + b"\n", max_bytes=64)
        # heading chunk + one full, unsplit paragraph chunk
        self.assertEqual(len(rep["chunks"]), 2)
        para_chunk = rep["chunks"][1]
        self.assertEqual(para_chunk["byte_len"], len(big))
        self.assertNotIn("\n", para_chunk["text"][:1])
        roundtrip(b"# H\n\n" + big + b"\n", rep)

    def test_consecutive_blocks_split_when_merged_size_exceeds_limit(self):
        raw = b"# H\n" + b"a" * 30 + b"\n" + b"b" * 30 + b"\n"
        rep = chunk_markdown(raw, max_bytes=40)
        roundtrip(raw, rep)
        # no chunk may exceed max_bytes unless it is a single large block
        for ch in rep["chunks"]:
            if len(ch["block_types"]) > 1:
                self.assertLessEqual(ch["byte_len"], 40)

    def test_tables_reported_in_chunk(self):
        raw = b"# H\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n"
        rep = chunk_markdown(raw, max_bytes=256)
        self.assertEqual(len(rep["chunks"][0]["tables"]), 1)
        self.assertEqual(rep["chunks"][0]["tables"][0]["headers"], ["a", "b"])


class HandbookFixtureTests(unittest.TestCase):
    def setUp(self):
        self.raw = (ROOT / "fixtures" / "rag_handbook.md").read_bytes()
        self.rep = chunk_markdown(self.raw)

    def test_structure(self):
        rep = self.rep
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["total_bytes"], len(self.raw))
        self.assertEqual(rep["heading_count"], 2)
        types = [b["type"] for b in rep["blocks"]]
        self.assertEqual(
            types,
            ["heading", "paragraph", "heading", "fenced_code",
             "indented_code", "table"],
        )
        self.assertEqual(
            rep["blocks"][0]["heading_path"], ["检索手册"]
        )

    def test_code_comment_not_heading(self):
        fence = [b for b in self.rep["blocks"] if b["type"] == "fenced_code"][0]
        self.assertEqual(fence["language"], "python")
        self.assertIn("# code comment not heading", fence["text"])
        indented = [b for b in self.rep["blocks"] if b["type"] == "indented_code"][0]
        self.assertIn("# indented code block", indented["text"])

    def test_table_cells(self):
        tbl = [b for b in self.rep["blocks"] if b["type"] == "table"][0]["table"]
        self.assertEqual(tbl["headers"], ["expr", "note", "status"])
        self.assertEqual(tbl["alignments"], ["left", "center", "right"])
        self.assertEqual(tbl["rows"][0], ["`a|b`", "pipe | ok", "ok"])
        self.assertEqual(tbl["rows"][1], ["short", "", ""])
        self.assertEqual(tbl["rows"][2], ["trim", "keep", "end"])

    def test_all_spans_roundtrip_on_crlf_utf8(self):
        roundtrip(self.raw, self.rep)


if __name__ == "__main__":
    unittest.main()
