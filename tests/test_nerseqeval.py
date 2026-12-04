import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nerseqeval import evaluate_ner, run_scenario
from nerseqeval.evaluator import (
    BOUNDARY_ONLY_MISMATCH,
    EMPTY_GOLD_ENTITIES,
    ILLEGAL_TRANSITION,
    INVALID_TAG,
    LENGTH_MISMATCH,
    UNCLOSED_ENTITY,
    _chunk,
)

ROOT = Path(__file__).resolve().parent.parent


def _seq(gold, pred, seq_id="s"):
    return {"seq_id": seq_id, "gold": gold, "pred": pred}


class TestChunking(unittest.TestCase):
    """Span decoding for the three schemes in lenient / strict modes."""

    def test_iob2_basic_spans(self):
        spans, diag = _chunk("IOB2", ["B-PER", "I-PER", "O", "B-LOC"], False)
        self.assertEqual(spans, [("PER", 0, 2), ("LOC", 3, 4)])
        self.assertEqual(diag, set())

    def test_iob2_lenient_recovers_lone_i(self):
        # A leading I without B must still produce a span (CoNLL heuristic).
        spans, diag = _chunk("IOB2", ["I-ORG", "I-ORG"], False)
        self.assertEqual(spans, [("ORG", 0, 2)])
        self.assertEqual(diag, set())
        # ... but strict mode flags the illegal I-B transition.
        spans, diag = _chunk("IOB2", ["I-ORG", "I-ORG"], True)
        self.assertEqual(spans, [("ORG", 0, 2)])
        self.assertEqual(diag, {ILLEGAL_TRANSITION})

    def test_iob2_type_change_closes_entity(self):
        spans, _ = _chunk("IOB2", ["B-ORG", "I-PER", "I-PER"], False)
        self.assertEqual(spans, [("ORG", 0, 1), ("PER", 1, 3)])
        _, diag = _chunk("IOB2", ["B-ORG", "I-PER", "I-PER"], True)
        self.assertEqual(diag, {ILLEGAL_TRANSITION})

    def test_iob1_adjacent_same_type_split(self):
        # Two adjacent PER entities must be split by B (legal IOB1).
        spans, diag = _chunk("IOB1", ["I-PER", "B-PER", "I-ORG"], True)
        self.assertEqual(spans, [("PER", 0, 1), ("PER", 1, 2), ("ORG", 2, 3)])
        self.assertEqual(diag, set())
        # Without the B, IOB1 merges them into one entity (lenient).
        spans, _ = _chunk("IOB1", ["I-PER", "I-PER"], False)
        self.assertEqual(spans, [("PER", 0, 2)])

    def test_iob1_b_requires_preceding_same_type_i(self):
        spans, diag = _chunk("IOB1", ["B-PER", "I-PER"], True)
        self.assertEqual(spans, [("PER", 0, 2)])
        self.assertEqual(diag, {ILLEGAL_TRANSITION})
        # B after an I of another type is also illegal.
        _, diag2 = _chunk("IOB1", ["I-ORG", "B-PER"], True)
        self.assertEqual(diag2, {ILLEGAL_TRANSITION})

    def test_iob1_leading_i_is_legal(self):
        spans, diag = _chunk("IOB1", ["I-PER", "I-PER"], True)
        self.assertEqual(spans, [("PER", 0, 2)])
        self.assertEqual(diag, set())

    def test_iob1_b_after_same_type_b_is_legal_split(self):
        # Three adjacent PER: I, then B twice -- every B follows a same-type
        # boundary token, so no illegal transition is reported.
        spans, diag = _chunk("IOB1", ["I-PER", "B-PER", "B-PER"], True)
        self.assertEqual(spans, [("PER", 0, 1), ("PER", 1, 2), ("PER", 2, 3)])
        self.assertEqual(diag, set())

    def test_iob1_b_at_sequence_start_is_illegal(self):
        self.assertEqual(_chunk("IOB1", ["B-PER"], True)[1], {ILLEGAL_TRANSITION})

    def test_iobes_well_formed_spans(self):
        spans, diag = _chunk("IOBES", ["S-LOC", "B-ORG", "E-ORG"], True)
        self.assertEqual(spans, [("LOC", 0, 1), ("ORG", 1, 3)])
        self.assertEqual(diag, set())

    def test_iobes_unclosed_entity(self):
        spans, diag = _chunk("IOBES", ["S-LOC", "B-ORG", "I-ORG"], True)
        self.assertEqual(spans, [("LOC", 0, 1), ("ORG", 1, 3)])
        self.assertEqual(diag, {UNCLOSED_ENTITY})

    def test_iobes_e_without_opener_is_singleton_and_illegal(self):
        spans, diag = _chunk("IOBES", ["E-ORG"], True)
        self.assertEqual(spans, [("ORG", 0, 1)])
        self.assertEqual(diag, {ILLEGAL_TRANSITION})
        # Lenient mode keeps the singleton span without diagnostics.
        spans, diag = _chunk("IOBES", ["E-ORG"], False)
        self.assertEqual(spans, [("ORG", 0, 1)])
        self.assertEqual(diag, set())

    def test_iobes_type_change_inside_entity(self):
        spans, diag = _chunk("IOBES", ["B-ORG", "I-PER", "E-PER"], True)
        self.assertEqual(spans, [("ORG", 0, 1), ("PER", 1, 3)])
        self.assertEqual(diag, {ILLEGAL_TRANSITION, UNCLOSED_ENTITY})

    def test_iobes_s_and_o_while_open(self):
        self.assertEqual(_chunk("IOBES", ["B-ORG", "S-PER"], True)[1],
                         {ILLEGAL_TRANSITION, UNCLOSED_ENTITY})
        self.assertEqual(_chunk("IOBES", ["B-ORG", "O"], True)[1],
                         {ILLEGAL_TRANSITION, UNCLOSED_ENTITY})
        # Lenient mode simply closes the open entity.
        self.assertEqual(_chunk("IOBES", ["B-ORG", "O"], False)[0], [("ORG", 0, 1)])

    def test_o_only(self):
        self.assertEqual(_chunk("IOB2", ["O", "O"], False)[0], [])
        self.assertEqual(_chunk("IOBES", ["O"], True)[0], [])


class TestHardErrors(unittest.TestCase):
    def test_length_mismatch_aborts(self):
        result = evaluate_ner("IOB2", [_seq(["B-PER", "O"], ["B-PER"])])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], LENGTH_MISMATCH)
        self.assertEqual(result["per_type"], {})
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(result["micro"], {"precision": 0.0, "recall": 0.0, "f1": 0.0})

    def test_length_check_precedes_tag_check(self):
        result = evaluate_ner("IOB2", [_seq(["B-PER", "X-PER"], ["B-PER"])])
        self.assertEqual(result["error_code"], LENGTH_MISMATCH)

    def test_invalid_tag_shapes(self):
        for bad in ["B", "-PER", "PER", "B-", "", "X-PER", "E-PER"]:
            with self.subTest(tag=bad):
                result = evaluate_ner("IOB2", [_seq([bad], ["O"])])
                self.assertEqual(result["error_code"], INVALID_TAG)

    def test_iobes_prefix_rejected_by_iob_schemes(self):
        result = evaluate_ner("IOB2", [_seq(["S-LOC"], ["S-LOC"])])
        self.assertEqual(result["error_code"], INVALID_TAG)
        result = evaluate_ner("IOB1", [_seq(["E-ORG"], ["E-ORG"])])
        self.assertEqual(result["error_code"], INVALID_TAG)

    def test_first_bad_sequence_is_reported(self):
        seqs = [
            _seq(["O"], ["O"], "ok"),
            _seq(["B-PER", "O"], ["B-PER"], "bad"),
        ]
        self.assertEqual(evaluate_ner("IOB2", seqs)["error_code"], LENGTH_MISMATCH)


class TestEntityLevelEvaluation(unittest.TestCase):
    def test_exact_span_match_is_required(self):
        # Token-wise identical first token, but entity spans differ entirely.
        result = evaluate_ner(
            "IOB2",
            [_seq(["B-PER", "I-PER"], ["B-PER", "O"])],
        )
        self.assertTrue(result["ok"])
        per = result["per_type"]["PER"]
        self.assertEqual((per["tp"], per["fp"], per["fn"], per["support"]), (0, 1, 1, 1))
        self.assertEqual(result["micro"]["f1"], 0.0)

    def test_strict_iob2_fixture_style_case(self):
        result = evaluate_ner(
            "IOB2",
            [_seq(["B-PER", "I-PER", "O", "B-ORG", "I-ORG"],
                  ["B-PER", "O", "O", "I-ORG", "I-ORG"])],
            strict=True,
        )
        self.assertIsNone(result["error_code"])
        self.assertEqual(result["per_type"]["PER"]["tp"], 0)
        self.assertEqual(result["per_type"]["ORG"]["tp"], 1)
        self.assertEqual(result["micro"],
                         {"precision": 0.5, "recall": 0.5, "f1": 0.5})
        self.assertEqual(result["diagnostics"],
                         [BOUNDARY_ONLY_MISMATCH, ILLEGAL_TRANSITION])

    def test_perfect_iob1_strict(self):
        result = evaluate_ner(
            "IOB1", [_seq(["I-PER", "B-PER", "I-ORG"],
                          ["I-PER", "B-PER", "I-ORG"])],
            strict=True,
        )
        self.assertEqual(result["micro"]["f1"], 1.0)
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(result["per_type"]["PER"]["support"], 2)
        self.assertEqual(result["per_type"]["ORG"]["support"], 1)

    def test_perfect_iobes_strict(self):
        result = evaluate_ner(
            "IOBES", [_seq(["S-LOC", "B-ORG", "E-ORG"],
                           ["S-LOC", "B-ORG", "E-ORG"])],
            strict=True,
        )
        self.assertEqual(result["micro"]["f1"], 1.0)
        self.assertEqual(result["diagnostics"], [])

    def test_types_from_pred_only_are_listed(self):
        result = evaluate_ner("IOB2", [_seq(["O"], ["B-LOC"])])
        self.assertIn("LOC", result["per_type"])
        loc = result["per_type"]["LOC"]
        self.assertEqual((loc["tp"], loc["fp"], loc["fn"]), (0, 1, 0))
        self.assertEqual(loc["support"], 0)
        self.assertEqual(result["micro"]["precision"], 0.0)
        self.assertEqual(result["micro"]["recall"], 0.0)

    def test_empty_gold_entities_diagnostic(self):
        result = evaluate_ner("IOB2", [_seq(["O", "O"], ["B-PER", "O"])])
        self.assertEqual(result["diagnostics"], [EMPTY_GOLD_ENTITIES])
        # Both sequences empty of entities: 0/0 collapses to zero metrics.
        blank = evaluate_ner("IOB2", [_seq(["O"], ["O"])])
        self.assertEqual(blank["diagnostics"], [EMPTY_GOLD_ENTITIES])
        for agg in ("micro", "macro", "weighted"):
            self.assertEqual(blank[agg], {"precision": 0.0, "recall": 0.0, "f1": 0.0})
        self.assertEqual(blank["per_type"], {})

    def test_boundary_only_mismatch_diagnostic(self):
        # Same type, overlapping spans but no identical (start, end).
        result = evaluate_ner(
            "IOBES",
            [_seq(["B-ORG", "I-ORG", "E-ORG"], ["S-ORG", "B-ORG", "E-ORG"])],
        )
        self.assertIn(BOUNDARY_ONLY_MISMATCH, result["diagnostics"])
        # Disjoint same-type spans are not boundary overlaps.
        disjoint = evaluate_ner(
            "IOB2", [_seq(["B-ORG", "O"], ["O", "B-ORG"])]
        )
        self.assertNotIn(BOUNDARY_ONLY_MISMATCH, disjoint["diagnostics"])
        # Exact match is not a mismatch.
        exact = evaluate_ner("IOB2", [_seq(["B-ORG"], ["B-ORG"])])
        self.assertNotIn(BOUNDARY_ONLY_MISMATCH, exact["diagnostics"])

    def test_diagnostics_deduped_and_sorted_across_sequences(self):
        result = evaluate_ner(
            "IOB2",
            [
                _seq(["I-PER", "O"], ["I-PER", "O"], "a"),
                _seq(["I-ORG", "O"], ["I-ORG", "O"], "b"),
            ],
            strict=True,
        )
        self.assertEqual(result["diagnostics"], [ILLEGAL_TRANSITION])

    def test_multi_sequence_spans_are_scoped_per_sequence(self):
        # Identical spans in two different sequences must count twice,
        # because seq_idx distinguishes entities across sequences.
        result = evaluate_ner(
            "IOB2",
            [_seq(["B-LOC"], ["B-LOC"], "a"), _seq(["B-LOC"], ["B-LOC"], "b")],
        )
        self.assertEqual(result["per_type"]["LOC"]["tp"], 2)
        self.assertEqual(result["per_type"]["LOC"]["support"], 2)


class TestAggregations(unittest.TestCase):
    def test_micro_macro_weighted_differ(self):
        # A: 2 gold entities, 1 tp, 1 fn, 1 fp.  B: 1 gold entity, exact.
        # IOBES keeps the continued A span explicitly inside B/E markers.
        result = evaluate_ner(
            "IOBES",
            [_seq(["B-A", "E-A", "O", "S-A", "S-B"],
                  ["B-A", "E-A", "S-A", "O", "S-B"])],
        )
        a, b = result["per_type"]["A"], result["per_type"]["B"]
        self.assertEqual((a["tp"], a["fp"], a["fn"], a["support"]), (1, 1, 1, 2))
        self.assertEqual((b["tp"], b["fp"], b["fn"], b["support"]), (1, 0, 0, 1))
        # micro: tp=2, fp=1, fn=1 -> P=R=F1=2/3
        self.assertEqual(result["micro"],
                         {"precision": 0.666667, "recall": 0.666667, "f1": 0.666667})
        # macro: unweighted mean over the two types -> (0.5 + 1.0) / 2
        self.assertEqual(result["macro"],
                         {"precision": 0.75, "recall": 0.75, "f1": 0.75})
        # weighted by support (A=2, B=1): (2*0.5 + 1*1)/3 = 2/3
        self.assertEqual(result["weighted"]["f1"], 0.666667)
        self.assertEqual(result["weighted"]["precision"], 0.666667)
        self.assertEqual(result["weighted"]["recall"], 0.666667)

    def test_weighted_with_zero_support_type(self):
        # Pure-FP type B has support 0; it must not poison the weighted
        # mean, which is normalised by the gold support (A=2 only).
        result = evaluate_ner(
            "IOBES",
            [_seq(["S-A", "O", "S-A"], ["S-A", "S-B", "S-A"])],
        )
        self.assertEqual(result["per_type"]["B"]["support"], 0)
        # A: tp=2, fp=0, fn=0 -> perfect; weighted therefore equals A.
        self.assertEqual(result["weighted"],
                         {"precision": 1.0, "recall": 1.0, "f1": 1.0})
        # Macro still averages over both types: B contributes zeros.
        self.assertEqual(result["macro"],
                         {"precision": 0.5, "recall": 0.5, "f1": 0.5})

    def test_six_decimal_rounding(self):
        result = evaluate_ner(
            "IOBES",
            [_seq(["B-A", "E-A", "O", "S-A", "S-B"],
                  ["B-A", "E-A", "S-A", "O", "S-B"])],
        )
        # Contract: rounded to at most 6 decimals (2/3 -> 0.666667).
        self.assertEqual(result["micro"]["precision"], 0.666667)
        for agg in ("micro", "macro", "weighted"):
            for value in result[agg].values():
                decimals = str(value).split(".")[1]
                self.assertLessEqual(len(decimals), 6)

    def test_macro_zero_when_no_types(self):
        result = evaluate_ner("IOB2", [_seq(["O"], ["O"])])
        self.assertEqual(result["macro"], {"precision": 0.0, "recall": 0.0, "f1": 0.0})
        self.assertEqual(result["weighted"], {"precision": 0.0, "recall": 0.0, "f1": 0.0})


class TestRunScenarioAndContract(unittest.TestCase):
    def test_run_scenario_keeps_order_and_fields(self):
        ops = [
            {"op": "evaluate", "scheme": "IOB2",
             "sequences": [_seq(["B-PER"], ["B-PER"])]},
            {"op": "evaluate", "scheme": "IOBES", "strict": True,
             "sequences": [_seq(["S-LOC"], ["S-LOC"])]},
        ]
        results = run_scenario(ops)
        self.assertEqual([r["scheme"] for r in results], ["IOB2", "IOBES"])
        self.assertEqual(results[0]["strict"], False)
        self.assertEqual(results[1]["strict"], True)
        for r in results:
            self.assertEqual(set(r), {
                "op", "ok", "error_code", "scheme", "strict",
                "micro", "macro", "weighted", "per_type", "diagnostics",
            })
            for agg in ("micro", "macro", "weighted"):
                self.assertEqual(set(r[agg]), {"precision", "recall", "f1"})

    def test_unsupported_scheme_raises(self):
        with self.assertRaises(ValueError):
            evaluate_ner("BIO", [_seq(["O"], ["O"])])


class TestCli(unittest.TestCase):
    def _run(self, *paths):
        return subprocess.run(
            [sys.executable, "-B", "nerseqeval_check.py", *paths],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

    def test_basic_fixture(self):
        proc = self._run("fixtures/basic_nerseqeval.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertIsNone(r0["error_code"])
        self.assertEqual(r0["scheme"], "IOB2")
        self.assertFalse(r0["strict"])
        self.assertEqual(r0["micro"]["f1"], 1.0)
        self.assertEqual(r0["macro"]["f1"], 1.0)
        self.assertEqual(r0["weighted"]["f1"], 1.0)
        self.assertEqual(r0["diagnostics"], [])

    def test_strict_fixture(self):
        proc = self._run("fixtures/strict_nerseqeval.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        iob2, iob1, iobes = rep["results"]
        # IOB2 strict: token-level coincidence no longer inflates the score.
        self.assertEqual(iob2["micro"]["f1"], 0.5)
        self.assertEqual(iob2["diagnostics"],
                         [BOUNDARY_ONLY_MISMATCH, ILLEGAL_TRANSITION])
        # IOB1 strict: legal adjacent same-type split, perfect score.
        self.assertEqual(iob1["micro"]["f1"], 1.0)
        self.assertEqual(iob1["diagnostics"], [])
        # IOBES strict: unclosed B/I entity is diagnosed.
        self.assertEqual(iobes["micro"]["f1"], 1.0)
        self.assertEqual(iobes["diagnostics"], [UNCLOSED_ENTITY])

    def test_no_args_exit_2(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 2)

    def test_missing_file_exit_1(self):
        proc = self._run("fixtures/does_not_exist.json")
        self.assertEqual(proc.returncode, 1)
        rep = json.loads(proc.stdout)[0]
        self.assertFalse(rep["valid"])
        self.assertIsNotNone(rep["error"])

    def test_invalid_schema_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"name": "x", "operations": []}), encoding="utf-8")
            proc = self._run(str(bad))
            self.assertEqual(proc.returncode, 1)
            rep = json.loads(proc.stdout)[0]
            self.assertFalse(rep["valid"])
            self.assertEqual(rep["results"], [])


if __name__ == "__main__":
    unittest.main()
