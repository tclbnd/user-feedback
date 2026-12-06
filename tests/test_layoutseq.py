"""Unit tests for layoutseq: schema validation, band/column reading order,
header/footer filtering and cross-page paragraph/table continuation."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from layoutseq import (
    LayoutSchemaError,
    evaluate_case,
    order_page_blocks,
    process_document,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def block(bid, btype, bbox, text=None, **extra):
    data = {"id": bid, "type": btype, "bbox": bbox}
    if text is not None:
        data["text"] = text
    data.update(extra)
    return data


def page(num, blocks=None, width=100, height=100):
    return {"page": num, "width": width, "height": height, "blocks": blocks or []}


def case(pages, config=None, name="unit_case"):
    op = {"op": "process", "pages": pages}
    if config is not None:
        op["config"] = config
    return {"name": name, "operations": [op]}


def run_process(pages, config=None):
    return process_document(pages, config)


def merged_by_id(result):
    return {b["id"]: b for b in result["merged_blocks"]}


# ---------------------------------------------------------------------------
# Fixture-driven tests
# ---------------------------------------------------------------------------

class BasicLayoutTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = FIXTURES / "basic_layout.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertEqual(r["page_orders"]["1"], ["b1", "b2"])
        self.assertEqual(len(r["merged_blocks"]), 2)


class StrictFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        payload = json.loads(
            (FIXTURES / "strict_layout.json").read_text(encoding="utf-8")
        )
        cls.rep = evaluate_case(payload)
        cls.result = cls.rep["results"][0]

    def test_case_valid(self):
        self.assertTrue(self.rep["valid"])
        self.assertIsNone(self.rep["error"])
        self.assertEqual(self.rep["name"], "strict_layout")

    def test_headers_and_footers_dropped_in_order(self):
        self.assertEqual(self.result["dropped_ids"], ["hdr1", "ftr1"])

    def test_page_one_column_major_order(self):
        # Full-width title forms its own band; the two-column body is one
        # band split by strict x-projection overlap -> whole left column
        # then whole right column (not row-by-row interleaving).
        self.assertEqual(
            self.result["page_orders"]["1"],
            ["title1", "l1", "l2", "r1", "r2"],
        )

    def test_later_page_orders(self):
        self.assertEqual(self.result["page_orders"]["2"], ["p2_cont", "t1"])
        self.assertEqual(self.result["page_orders"]["3"], ["t2"])
        self.assertEqual(set(self.result["page_orders"]), {"1", "2", "3"})

    def test_paragraph_hyphen_continuation(self):
        by_id = merged_by_id(self.result)
        para = by_id["r2"]
        self.assertEqual(para["id"], "r2")  # first source id wins
        self.assertEqual(para["source_ids"], ["r2", "p2_cont"])
        self.assertEqual(para["pages"], [1, 2])
        self.assertEqual(para["type"], "paragraph")
        self.assertEqual(para["text"], "Cross-page tokenization works.")
        self.assertIsNone(para["rows"])
        self.assertFalse(para["has_header_row"])
        self.assertEqual(para["deduped_headers"], 0)
        # The continuation source no longer appears as a standalone block.
        self.assertNotIn("p2_cont", by_id)

    def test_table_continuation_dedupes_header(self):
        by_id = merged_by_id(self.result)
        table = by_id["t1"]
        self.assertEqual(table["source_ids"], ["t1", "t2"])
        self.assertEqual(table["pages"], [2, 3])
        self.assertEqual(table["type"], "table")
        self.assertTrue(table["has_header_row"])
        self.assertEqual(table["deduped_headers"], 1)
        self.assertEqual(
            table["rows"],
            [["K", "V"], ["a", "1"], ["b", "2"]],
        )
        self.assertEqual(table["text"], "")
        self.assertNotIn("t2", by_id)

    def test_merged_blocks_in_document_reading_order(self):
        # Six merged blocks: the two cross-page groups keep their first
        # source id (r2 paragraph group, t1 table group).
        self.assertEqual(
            [b["id"] for b in self.result["merged_blocks"]],
            ["title1", "l1", "l2", "r1", "r2", "t1"],
        )
        # r1 is a standalone complete paragraph at index 3; the cross-page
        # paragraph group anchored at r2 follows it at index 4.
        self.assertEqual(self.result["merged_blocks"][3]["id"], "r1")
        self.assertEqual(self.result["merged_blocks"][4]["id"], "r2")
        self.assertEqual(
            self.result["merged_blocks"][4]["source_ids"], ["r2", "p2_cont"]
        )


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

class CaseSchemaTest(unittest.TestCase):
    def assert_invalid(self, payload):
        with self.assertRaises(LayoutSchemaError):
            evaluate_case(payload)

    def test_payload_must_be_object(self):
        with self.assertRaises(LayoutSchemaError):
            evaluate_case([1, 2, 3])  # type: ignore[arg-type]
        with self.assertRaises(LayoutSchemaError):
            evaluate_case(None)  # type: ignore[arg-type]

    def test_name_rules(self):
        self.assert_invalid({"operations": [{"op": "process", "pages": []}]})
        self.assert_invalid({"name": "", "operations": []})
        self.assert_invalid({"name": "   ", "operations": []})
        self.assert_invalid({"name": 123, "operations": []})

    def test_operations_rules(self):
        self.assert_invalid({"name": "x"})
        self.assert_invalid({"name": "x", "operations": []})
        self.assert_invalid({"name": "x", "operations": "nope"})
        self.assert_invalid({"name": "x", "operations": [{"op": "other"}]})
        self.assert_invalid({"name": "x", "operations": ["nope"]})

    def test_missing_pages_raises(self):
        self.assert_invalid({"name": "x", "operations": [{"op": "process"}]})

    def test_process_document_requires_non_empty_pages(self):
        with self.assertRaises(LayoutSchemaError):
            process_document([])
        with self.assertRaises(LayoutSchemaError):
            process_document(None)  # type: ignore[arg-type]


class ConfigSchemaTest(unittest.TestCase):
    def test_default_config_is_valid(self):
        r = process_document(
            [page(1, [block("a", "paragraph", [0, 0, 10, 10], "x")])]
        )
        self.assertEqual(r["page_orders"]["1"], ["a"])

    def test_unknown_config_key_rejected(self):
        with self.assertRaises(LayoutSchemaError):
            process_document([page(1)], {"bogus": 1})
        with self.assertRaises(LayoutSchemaError):
            order_page_blocks(page(1), {"full_width_ratio": 0.5, "x": 1})

    def test_config_must_be_object(self):
        with self.assertRaises(LayoutSchemaError):
            process_document([page(1)], [1, 2])  # type: ignore[arg-type]

    def test_drop_flag_must_be_boolean(self):
        for bad in ("true", 1, 0, None):
            with self.assertRaises(LayoutSchemaError):
                process_document(
                    [page(1)], {"drop_running_headers_footers": bad}
                )

    def test_ratio_domain(self):
        for bad in (0, -0.1, 1.01, "0.6", True, False,
                    float("nan"), float("inf")):
            with self.assertRaises(LayoutSchemaError):
                process_document([page(1)], {"full_width_ratio": bad})

    def test_ratio_boundaries_accepted(self):
        for good in (0.0001, 0.6, 0.8, 1.0):
            r = process_document([page(1)], {"full_width_ratio": good})
            self.assertEqual(r["page_orders"]["1"], [])


class PageSchemaTest(unittest.TestCase):
    def test_page_must_be_object(self):
        with self.assertRaises(LayoutSchemaError):
            process_document(["not-a-page"])  # type: ignore[list-item]

    def test_page_number_rules(self):
        base = {"width": 100, "height": 100, "blocks": []}
        for bad_page in (None, 0, -3, 1.5, True, False, "1"):
            p = dict(base, page=bad_page)
            with self.assertRaises(LayoutSchemaError):
                process_document([p])

    def test_page_numbers_must_be_strictly_increasing(self):
        with self.assertRaises(LayoutSchemaError):
            process_document([page(1), page(1)])
        with self.assertRaises(LayoutSchemaError):
            process_document([page(3), page(2)])
        # Gaps are allowed: only strict increase is required.
        r = process_document([page(1), page(3)])
        self.assertEqual(list(r["page_orders"]), ["1", "3"])

    def test_dimensions_rules(self):
        for bad_w in (0, -10, True, "100", float("nan"), float("inf"), None):
            with self.assertRaises(LayoutSchemaError):
                process_document([page(1, width=bad_w)])  # type: ignore[arg-type]
        for bad_h in (0, -10, False, "100", float("nan"), float("inf"), None):
            with self.assertRaises(LayoutSchemaError):
                process_document([page(1, height=bad_h)])  # type: ignore[arg-type]

    def test_blocks_must_be_list(self):
        p = page(1)
        p["blocks"] = {"id": "x"}
        with self.assertRaises(LayoutSchemaError):
            process_document([p])


class BlockSchemaTest(unittest.TestCase):
    def _one(self, blk):
        return process_document([page(1, [blk])])

    def test_block_must_be_object(self):
        with self.assertRaises(LayoutSchemaError):
            order_page_blocks(page(1, ["nope"]))  # type: ignore[list-item]

    def test_id_rules(self):
        good_bbox = [0, 0, 10, 10]
        for bad_id in ("", " ", "has space", "tab\there", " leading", "trailing "):
            with self.assertRaises(LayoutSchemaError):
                self._one(block(bad_id, "paragraph", good_bbox, "x"))
        with self.assertRaises(LayoutSchemaError):
            self._one(block(123, "paragraph", good_bbox, "x"))  # type: ignore[arg-type]

    def test_duplicate_id_within_page(self):
        p = page(1, [
            block("dup", "paragraph", [0, 0, 10, 10], "a"),
            block("dup", "paragraph", [0, 20, 10, 30], "b"),
        ])
        with self.assertRaises(LayoutSchemaError):
            process_document([p])

    def test_duplicate_id_across_pages(self):
        with self.assertRaises(LayoutSchemaError):
            process_document([
                page(1, [block("dup", "paragraph", [0, 0, 10, 10], "a")]),
                page(2, [block("dup", "paragraph", [0, 0, 10, 10], "b")]),
            ])

    def test_invalid_type(self):
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "annotation", [0, 0, 10, 10], "x"))

    def test_bbox_shape_and_numbers(self):
        for bad_bbox in (
            [0, 0, 10],
            [0, 0, 10, 10, 5],
            "0,0,10,10",
            [0, 0, 10, "10"],
            [0, 0, True, 10],   # bool is not a number
            [0, 0, float("nan"), 10],
            [0, 0, float("inf"), 10],
            [10, 0, 10, 10],    # zero width
            [0, 10, 10, 10],    # zero height
            [10, 0, 5, 10],     # reversed x
            [0, 10, 10, 5],     # reversed y
        ):
            with self.assertRaises(LayoutSchemaError):
                self._one(block("b", "paragraph", bad_bbox, "x"))  # type: ignore[arg-type]

    def test_bbox_must_stay_inside_page(self):
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "paragraph", [0, 0, 101, 10], "x"))
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "paragraph", [0, 90, 10, 101], "x"))
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "paragraph", [-1, 0, 10, 10], "x"))
        # Edge-aligned boxes are valid (the strict fixture uses 0/100 edges).
        r = self._one(block("b", "header", [0, 0, 100, 6], "hdr"))
        self.assertEqual(r["dropped_ids"], ["b"])

    def test_text_must_be_string_when_present(self):
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "paragraph", [0, 0, 10, 10], 123))  # type: ignore[arg-type]
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "paragraph", [0, 0, 10, 10], ["x"]))  # type: ignore[arg-type]

    def test_explicit_null_text_defaults_to_empty(self):
        blk = block("b", "paragraph", [0, 0, 10, 10], "x")
        blk["text"] = None
        r = self._one(blk)
        self.assertEqual(r["merged_blocks"][0]["text"], "")

    def test_has_header_row_rules(self):
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "paragraph", [0, 0, 10, 10], "x",
                            has_header_row=True))
        with self.assertRaises(LayoutSchemaError):
            self._one(block("t", "table", [0, 0, 10, 10],
                            rows=[["a"]], has_header_row="yes"))  # type: ignore[arg-type]
        # Explicit false on a non-table is fine.
        r = self._one(block("b", "paragraph", [0, 0, 10, 10], "x",
                           has_header_row=False))
        self.assertEqual(r["merged_blocks"][0]["has_header_row"], False)

    def test_rows_schema(self):
        good = block("t", "table", [0, 0, 10, 10], rows=[["K", "V"], ["1", "2"]])
        self._one(good)
        for bad_rows in (
            [],
            [[]],
            [["a", "b"], ["c"]],          # ragged
            [["a", 1]],                    # non-string cell
            [["a"], ["b", "c"]],           # ragged
            "rows",
        ):
            with self.assertRaises(LayoutSchemaError):
                self._one(block("t", "table", [0, 0, 10, 10], rows=bad_rows))  # type: ignore[arg-type]

    def test_rows_only_on_tables(self):
        with self.assertRaises(LayoutSchemaError):
            self._one(block("b", "paragraph", [0, 0, 10, 10], "x",
                            rows=[["a"]]))


# ---------------------------------------------------------------------------
# Page ordering
# ---------------------------------------------------------------------------

class OrderingTest(unittest.TestCase):
    def test_header_footer_filtered_and_sorted(self):
        p = page(1, [
            block("f2", "footer", [0, 95, 100, 100], "F2"),
            block("body", "paragraph", [10, 40, 90, 60], "body"),
            block("h2", "header", [0, 2, 100, 8], "H2"),
            block("h1", "header", [0, 0, 100, 5], "H1"),
            block("f1", "footer", [0, 90, 100, 94], "F1"),
        ])
        ordered, dropped = order_page_blocks(p)
        self.assertEqual(dropped, ["h1", "h2", "f1", "f2"])
        self.assertEqual([b["id"] for b in ordered], ["body"])

    def test_disabling_filter_keeps_header_footer(self):
        p = page(1, [
            block("hdr", "header", [0, 0, 100, 8], "H"),
            block("body", "paragraph", [10, 20, 90, 40], "body"),
            block("ftr", "footer", [0, 92, 100, 100], "F"),
        ])
        ordered, dropped = order_page_blocks(
            p, {"drop_running_headers_footers": False}
        )
        self.assertEqual(dropped, [])
        self.assertEqual([b["id"] for b in ordered], ["hdr", "body", "ftr"])

    def test_two_column_reads_whole_left_column_first(self):
        p = page(1, [
            block("r1", "paragraph", [55, 22, 95, 40], "Right top."),
            block("l1", "paragraph", [5, 22, 45, 40], "Left top."),
            block("l2", "paragraph", [5, 45, 45, 65], "Left bottom."),
            block("r2", "paragraph", [55, 45, 95, 65], "Right bottom."),
            block("title", "title", [10, 10, 90, 18], "Title"),
        ])
        ordered, _ = order_page_blocks(p)
        self.assertEqual(
            [b["id"] for b in ordered],
            ["title", "l1", "l2", "r1", "r2"],
        )

    def test_touching_x_edges_are_strictly_separate_columns(self):
        # Left column ends exactly where the right column begins: strict
        # overlap requires positive intersection, so no cross-column merge.
        p = page(1, [
            block("l1", "paragraph", [0, 10, 45, 55], "L1"),
            block("r1", "paragraph", [45, 10, 90, 55], "R1"),
            block("l2", "paragraph", [0, 65, 45, 95], "L2"),
            block("r2", "paragraph", [45, 65, 90, 95], "R2"),
        ])
        ordered, _ = order_page_blocks(p)
        self.assertEqual([b["id"] for b in ordered], ["l1", "l2", "r1", "r2"])

    def test_overlapping_projections_cluster_into_one_column(self):
        # Both boxes are narrower than the full-width threshold and their x
        # projections overlap strictly, so they form a single column.
        p = page(1, [
            block("a", "paragraph", [0, 0, 55, 20], "A"),
            block("b", "paragraph", [50, 30, 95, 50], "B"),
        ])
        ordered, _ = order_page_blocks(p, {"full_width_ratio": 1.0})
        self.assertEqual([b["id"] for b in ordered], ["a", "b"])

    def test_full_width_ratio_equality_classifies_as_band(self):
        # Title width is exactly 60/100 = default full_width_ratio (0.6).
        def layout():
            return page(1, [
                block("t", "title", [20, 0, 80, 12], "T"),
                block("a", "paragraph", [5, 20, 45, 55], "A"),
                block("b", "paragraph", [55, 20, 95, 55], "B"),
                block("c", "paragraph", [5, 65, 45, 95], "C"),
                block("d", "paragraph", [55, 65, 95, 95], "D"),
            ])

        ordered_default, _ = order_page_blocks(layout())
        self.assertEqual(
            [b["id"] for b in ordered_default], ["t", "a", "c", "b", "d"]
        )
        # A stricter ratio turns the title into a non-full block; its x
        # projection overlaps both columns, collapsing the band into one
        # (y0, x0, id)-sorted column -> row interleaving.
        ordered_strict, _ = order_page_blocks(
            layout(), {"full_width_ratio": 0.61}
        )
        self.assertEqual(
            [b["id"] for b in ordered_strict], ["t", "a", "b", "c", "d"]
        )

    def test_ratio_one_requires_absolute_page_width(self):
        p = page(1, [
            block("fw", "title", [0, 0, 100, 10], "Full"),
            block("narrow", "paragraph", [10, 20, 90, 40], "Narrow"),
        ])
        ordered, _ = order_page_blocks(p, {"full_width_ratio": 1.0})
        self.assertEqual([b["id"] for b in ordered], ["fw", "narrow"])

    def test_empty_page_orders_nothing(self):
        ordered, dropped = order_page_blocks(page(1, []))
        self.assertEqual(ordered, [])
        self.assertEqual(dropped, [])

    def test_same_position_tie_breaks_by_id(self):
        p = page(1, [
            block("z", "paragraph", [10, 10, 20, 20], "z"),
            block("a", "paragraph", [10, 10, 20, 20], "a"),
            block("m", "paragraph", [10, 10, 20, 20], "m"),
        ])
        ordered, _ = order_page_blocks(p)
        self.assertEqual([b["id"] for b in ordered], ["a", "m", "z"])

    def test_dropped_ids_collected_per_page_in_sort_order(self):
        result = process_document([
            page(1, [
                block("f", "footer", [0, 95, 100, 100], "F"),
                block("h", "header", [0, 0, 100, 6], "H"),
            ]),
            page(2, [
                block("f2", "footer", [0, 95, 100, 100], "F2"),
            ]),
        ])
        self.assertEqual(result["dropped_ids"], ["h", "f", "f2"])
        self.assertEqual(list(result["page_orders"]), ["1", "2"])


# ---------------------------------------------------------------------------
# Cross-page paragraph continuation
# ---------------------------------------------------------------------------

class ParagraphContinuationTest(unittest.TestCase):
    def test_english_hyphen_debreak(self):
        r = run_process([
            page(1, [block("p1", "paragraph", [5, 80, 95, 95],
                           "Cross-page token-")]),
            page(2, [block("p2", "paragraph", [5, 10, 45, 30],
                           "ization works.")]),
        ])
        merged = r["merged_blocks"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["text"], "Cross-page tokenization works.")
        self.assertEqual(merged[0]["source_ids"], ["p1", "p2"])
        self.assertEqual(merged[0]["pages"], [1, 2])

    def test_unicode_hyphen_debreak(self):
        r = run_process([
            page(1, [block("p1", "paragraph", [0, 0, 100, 20],
                           "co‐oper-")]),
            page(2, [block("p2", "paragraph", [0, 0, 100, 20], "ation")]),
        ])
        # The trailing break hyphen is removed; the internal Unicode hyphen
        # in "co‐oper" is preserved.
        self.assertEqual(r["merged_blocks"][0]["text"], "co‐operation")

    def test_chinese_paragraph_joins_without_space(self):
        r = run_process([
            page(1, [block("c1", "paragraph", [5, 80, 95, 95],
                           "多模态文档解析管线正在")]),
            page(2, [block("c2", "paragraph", [5, 10, 95, 30],
                           "改变下游语料的整理方式。")]),
        ])
        self.assertEqual(
            r["merged_blocks"][0]["text"],
            "多模态文档解析管线正在改变下游语料的整理方式。",
        )

    def test_latin_unfinished_fragment_joins_with_space(self):
        r = run_process([
            page(1, [block("p1", "paragraph", [0, 0, 100, 20],
                           "The quick brown")]),
            page(2, [block("p2", "paragraph", [0, 0, 100, 20],
                           "fox jumps.")]),
        ])
        self.assertEqual(
            r["merged_blocks"][0]["text"], "The quick brown fox jumps."
        )

    def test_complete_sentence_is_not_merged(self):
        r = run_process([
            page(1, [block("p1", "paragraph", [0, 0, 100, 20],
                           "First paragraph ends.")]),
            page(2, [block("p2", "paragraph", [0, 0, 100, 20],
                           "Second paragraph begins.")]),
        ])
        self.assertEqual(len(r["merged_blocks"]), 2)
        self.assertEqual([b["id"] for b in r["merged_blocks"]], ["p1", "p2"])
        self.assertEqual(
            r["merged_blocks"][0]["text"], "First paragraph ends."
        )

    def test_chinese_terminal_period_blocks_merge(self):
        r = run_process([
            page(1, [block("c1", "paragraph", [0, 0, 100, 20],
                           "第一段已经完整结束。")]),
            page(2, [block("c2", "paragraph", [0, 0, 100, 20],
                           "第二段开始。")]),
        ])
        self.assertEqual(len(r["merged_blocks"]), 2)

    def test_terminal_inside_closing_quote_blocks_merge(self):
        r = run_process([
            page(1, [block("p1", "paragraph", [0, 0, 100, 20],
                           'He said "done."')]),
            page(2, [block("p2", "paragraph", [0, 0, 100, 20], "Next.")]),
        ])
        self.assertEqual(len(r["merged_blocks"]), 2)

    def test_three_page_paragraph_chain_through_single_block_page(self):
        r = run_process([
            page(1, [block("a", "paragraph", [0, 0, 100, 20], "alpha-")]),
            page(2, [block("b", "paragraph", [0, 0, 100, 20], "beta")]),
            page(3, [block("c", "paragraph", [0, 0, 100, 20], "gamma")]),
        ])
        merged = r["merged_blocks"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["source_ids"], ["a", "b", "c"])
        self.assertEqual(merged[0]["pages"], [1, 2, 3])
        # a->b is a hyphen de-break (no space); b->c is a plain Latin join.
        self.assertEqual(merged[0]["text"], "alphabeta gamma")

    def test_empty_retained_page_breaks_chain(self):
        r = run_process([
            page(1, [block("p1", "paragraph", [0, 0, 100, 20], "unfinished")]),
            page(2, [block("h", "header", [0, 0, 100, 6], "Running Header")]),
            page(3, [block("p3", "paragraph", [0, 0, 100, 20],
                           "continuation")]),
        ])
        self.assertEqual(r["dropped_ids"], ["h"])
        self.assertEqual(
            [b["id"] for b in r["merged_blocks"]], ["p1", "p3"]
        )
        self.assertEqual(len(r["merged_blocks"]), 2)


# ---------------------------------------------------------------------------
# Cross-page table continuation
# ---------------------------------------------------------------------------

class TableContinuationTest(unittest.TestCase):
    def _table(self, bid, rows, header=True, text="", bbox=None):
        return block(
            bid, "table", bbox or [10, 10, 90, 40], text=text,
            rows=rows, has_header_row=header,
        )

    def test_equal_columns_merge_and_strip_repeated_header(self):
        r = run_process([
            page(2, [self._table("t1", [["K", "V"], ["a", "1"]],
                                 text="Table one")]),
            page(3, [self._table("t2", [["K", "V"], ["b", "2"]],
                                 text="Table two")]),
        ])
        merged = r["merged_blocks"]
        self.assertEqual(len(merged), 1)
        t = merged[0]
        self.assertEqual(t["id"], "t1")
        self.assertEqual(t["source_ids"], ["t1", "t2"])
        self.assertEqual(t["pages"], [2, 3])
        self.assertEqual(t["rows"], [["K", "V"], ["a", "1"], ["b", "2"]])
        self.assertTrue(t["has_header_row"])
        self.assertEqual(t["deduped_headers"], 1)
        self.assertEqual(t["text"], "Table one\nTable two")

    def test_empty_table_texts_join_to_empty(self):
        r = run_process([
            page(1, [self._table("t1", [["A"], ["1"]], text="")]),
            page(2, [self._table("t2", [["A"], ["2"]], text="")]),
        ])
        self.assertEqual(r["merged_blocks"][0]["text"], "")

    def test_column_mismatch_prevents_merge(self):
        r = run_process([
            page(1, [self._table("t1", [["K", "V"], ["a", "1"]])]),
            page(2, [self._table("t2", [["K", "V", "W"], ["b", "2", "3"]])]),
        ])
        self.assertEqual(len(r["merged_blocks"]), 2)
        self.assertEqual([b["id"] for b in r["merged_blocks"]], ["t1", "t2"])
        self.assertEqual(
            r["merged_blocks"][1]["rows"],
            [["K", "V", "W"], ["b", "2", "3"]],
        )
        self.assertEqual(r["merged_blocks"][1]["deduped_headers"], 0)

    def test_continuation_without_header_flag_keeps_all_rows(self):
        r = run_process([
            page(1, [self._table("t1", [["K", "V"], ["a", "1"]], header=True)]),
            page(2, [self._table("t2", [["b", "2"], ["c", "3"]], header=False)]),
        ])
        t = r["merged_blocks"][0]
        self.assertEqual(
            t["rows"],
            [["K", "V"], ["a", "1"], ["b", "2"], ["c", "3"]],
        )
        self.assertEqual(t["deduped_headers"], 0)

    def test_three_page_table_chain_dedupes_each_header(self):
        r = run_process([
            page(1, [self._table("t1", [["H1", "H2"], ["r1", "x"]])]),
            page(2, [self._table("t2", [["H1", "H2"], ["r2", "y"]])]),
            page(3, [self._table("t3", [["H1", "H2"], ["r3", "z"]])]),
        ])
        t = r["merged_blocks"][0]
        self.assertEqual(t["source_ids"], ["t1", "t2", "t3"])
        self.assertEqual(t["pages"], [1, 2, 3])
        self.assertEqual(
            t["rows"],
            [["H1", "H2"], ["r1", "x"], ["r2", "y"], ["r3", "z"]],
        )
        self.assertEqual(t["deduped_headers"], 2)

    def test_table_without_rows_does_not_merge(self):
        r = run_process([
            page(1, [block("t1", "table", [10, 10, 90, 40], text="no rows")]),
            page(2, [block("t2", "table", [10, 10, 90, 40], text="still no rows")]),
        ])
        self.assertEqual(len(r["merged_blocks"]), 2)


# ---------------------------------------------------------------------------
# End-to-end evaluation / CLI
# ---------------------------------------------------------------------------

class EvaluateCaseTest(unittest.TestCase):
    def test_multiple_operations(self):
        payload = {
            "name": "multi",
            "operations": [
                {"op": "process",
                 "pages": [page(1, [block("a", "paragraph", [0, 0, 10, 10], "a")])]},
                {"op": "process",
                 "pages": [page(1, [block("b", "paragraph", [0, 0, 10, 10], "b")])]},
            ],
        }
        rep = evaluate_case(payload)
        self.assertTrue(rep["valid"])
        self.assertEqual(len(rep["results"]), 2)
        self.assertEqual(rep["results"][0]["merged_blocks"][0]["id"], "a")
        self.assertEqual(rep["results"][1]["merged_blocks"][0]["id"], "b")

    def test_invalid_operation_raises(self):
        payload = {"name": "x", "operations": [{"op": "summarize", "pages": []}]}
        with self.assertRaises(LayoutSchemaError):
            evaluate_case(payload)


class CliTest(unittest.TestCase):
    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "layoutseq_check.py"), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_no_args_returns_usage_exit_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)

    def test_strict_fixture_cli_success(self):
        proc = self._run_cli(str(FIXTURES / "strict_layout.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertIsNone(reports[0]["error"])
        result = reports[0]["results"][0]
        self.assertEqual(
            result["page_orders"]["1"],
            ["title1", "l1", "l2", "r1", "r2"],
        )

    def test_invalid_case_cli_exit_1(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as fh:
            json.dump(
                {"name": "bad",
                 "operations": [{"op": "process", "pages": []}]},
                fh,
            )
            tmp_path = fh.name
        try:
            proc = self._run_cli(tmp_path)
            self.assertEqual(proc.returncode, 1)
            reports = json.loads(proc.stdout)
            self.assertEqual(len(reports), 1)
            self.assertFalse(reports[0]["valid"])
            self.assertIsNone(reports[0]["results"])
            self.assertIsInstance(reports[0]["error"], str)
            self.assertTrue(reports[0]["error"])
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    def test_missing_file_cli_exit_1(self):
        proc = self._run_cli(str(ROOT / "does_not_exist.json"))
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertFalse(reports[0]["valid"])


if __name__ == "__main__":
    unittest.main()
