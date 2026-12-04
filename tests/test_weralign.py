import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from weralign.metrics import _align, _tokenize, evaluate_asr  # noqa: E402


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "weralign_check.py", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class TestFixturesCli(unittest.TestCase):
    def test_basic_fixture_cli(self):
        proc = _run_cli("fixtures/basic_weralign.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"])
        res = data[0]["results"][0]
        self.assertEqual(res["counts"], {"H": 4, "S": 1, "D": 0, "I": 0})
        self.assertEqual(res["error_rate"], 0.2)
        self.assertEqual(len(res["per_utterance"]), 2)
        self.assertEqual(res["per_utterance"][0]["error_rate"], 0.0)
        self.assertEqual(res["substitutions"], [{"ref": "the", "hyp": "a", "count": 1}])
        self.assertEqual(res["diagnostics"], [])

    def test_strict_fixture_cli(self):
        proc = _run_cli("fixtures/strict_weralign.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"])
        results = data[0]["results"]
        self.assertEqual(len(results), 2)

        word, char = results
        self.assertEqual(word["unit"], "word")
        self.assertEqual(word["counts"], {"H": 8, "S": 0, "D": 2, "I": 5})
        self.assertEqual(word["error_rate"], 0.7)
        self.assertEqual(word["mer"], 0.466667)
        self.assertEqual(word["wip"], 0.492308)
        self.assertEqual(word["wil"], 0.507692)
        self.assertEqual(word["substitutions"], [])
        self.assertEqual(
            word["deletions"],
            [{"token": "three", "count": 1}, {"token": "two", "count": 1}],
        )
        self.assertEqual(
            [row["token"] for row in word["insertions"]],
            ["alpha", "beta", "delta", "gamma", "noise"],
        )
        utt_ids = [row["utt_id"] for row in word["per_utterance"]]
        self.assertEqual(utt_ids, ["u1", "u2", "u3", "u4"])
        self.assertEqual(word["per_utterance"][0]["error_rate"], 0.0)
        self.assertEqual(word["per_utterance"][1]["error_rate"], 0.5)
        self.assertEqual(word["per_utterance"][2]["error_rate"], 4.0)
        self.assertIsNone(word["per_utterance"][3]["error_rate"])
        self.assertEqual(
            word["diagnostics"], ["EMPTY_REFERENCE", "HALLUCINATION_RISK"]
        )

        self.assertEqual(char["unit"], "char")
        self.assertEqual(char["counts"], {"H": 6, "S": 1, "D": 3, "I": 0})
        self.assertEqual(char["error_rate"], 0.4)
        self.assertEqual(
            char["substitutions"], [{"ref": "识", "hyp": "实", "count": 1}]
        )
        self.assertEqual(
            [row["token"] for row in char["deletions"]], ["习", "型", "模"]
        )
        self.assertEqual(char["diagnostics"], [])

    def test_multiple_inputs_and_exit(self):
        proc = _run_cli(
            "fixtures/basic_weralign.json", "fixtures/strict_weralign.json"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual([d["name"] for d in data], ["basic_weralign", "strict_weralign"])

    def test_no_args_exit_2(self):
        self.assertEqual(_run_cli().returncode, 2)

    def test_invalid_json_exit_1(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write("{not json")
            path = fh.name
        try:
            proc = _run_cli(path)
        finally:
            Path(path).unlink()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data[0]["valid"])
        self.assertIsNotNone(data[0]["error"])
        self.assertEqual(data[0]["results"], [])

    def test_invalid_schema_exit_1(self):
        payload = {"name": "bad", "operations": [{"op": "evaluate", "unit": "token", "pairs": []}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(payload, fh)
            path = fh.name
        try:
            proc = _run_cli(path)
        finally:
            Path(path).unlink()
        self.assertEqual(proc.returncode, 1, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data[0]["valid"])
        self.assertIsNotNone(data[0]["error"])
        self.assertEqual(data[0]["results"], [])


class TestTokenization(unittest.TestCase):
    def test_punctuation_splits_and_diacritics(self):
        toks = _tokenize(
            "Café, 打开 空调!", "word", True, True, {"uh", "um"}
        )
        self.assertEqual(toks, ["cafe", "打", "开", "空", "调"])

    def test_fillers_removed_case_insensitively(self):
        toks = _tokenize("Hello Uh UM world", "word", True, False, {"uh", "um"})
        self.assertEqual(toks, ["hello", "world"])

    def test_char_unit_drops_whitespace_keeps_unicode_punctuation_none(self):
        toks = _tokenize("深度 学习模型!", "char", False, False, set())
        # normalize=False: punctuation and whitespace handling still applies
        self.assertNotIn(" ", toks)
        self.assertEqual(toks, ["深", "度", "学", "习", "模", "型", "!"])

    def test_char_unit_strips_punctuation_when_normalized(self):
        toks = _tokenize("深度学习模型!", "char", True, False, set())
        self.assertEqual(toks, ["深", "度", "学", "习", "模", "型"])

    def test_normalize_false_preserves_case_and_punctuation(self):
        toks = _tokenize("Hello, World", "word", False, False, set())
        self.assertEqual(toks, ["Hello,", "World"])

    def test_mixed_cjk_latin_tokens(self):
        toks = _tokenize("ASR 语音识别 ok", "word", True, False, set())
        self.assertEqual(toks, ["asr", "语", "音", "识", "别", "ok"])


class TestAlignment(unittest.TestCase):
    def test_substitution(self):
        steps = _align(["a", "b", "c"], ["a", "x", "c"])
        self.assertEqual(steps, [("a", "a"), ("b", "x"), ("c", "c")])

    def test_deletion_preferred_over_insertion_on_tie(self):
        # "a" -> "b": substitution cost 1 == del+ins cost 2, but tie in
        # diagonal is impossible here; check del > ins ordering on a tie.
        steps = _align(["a", "b"], ["a"])
        self.assertEqual(steps, [("a", "a"), ("b", None)])

    def test_insertion(self):
        steps = _align(["a"], ["a", "b", "c"])
        self.assertEqual(steps, [("a", "a"), (None, "b"), (None, "c")])

    def test_deterministic_repeatable(self):
        ref = list("abcdef")
        hyp = list("abxyzf")
        first = _align(ref, hyp)
        for _ in range(5):
            self.assertEqual(_align(ref, hyp), first)


class TestMicroAverage(unittest.TestCase):
    def test_corpus_counts_not_macro(self):
        result = evaluate_asr(
            "word",
            [
                {"utt_id": "a", "reference": "a b c d e f g h i j", "hypothesis": "a b c d e f g h i j"},
                {"utt_id": "b", "reference": "x y z", "hypothesis": "x"},
            ],
        )
        # Aggregate: 13 refs, 2 errors -> 2/13, not macro (0 + 2/3)/2 = 0.3333.
        self.assertEqual(result["counts"], {"H": 11, "S": 0, "D": 2, "I": 0})
        self.assertEqual(result["error_rate"], 0.153846)
        self.assertEqual(result["mer"], 0.153846)
        self.assertEqual(result["wip"], 0.846154)
        self.assertEqual(result["wil"], 0.153846)

    def test_long_utterance_dominates(self):
        result = evaluate_asr(
            "word",
            [
                {"utt_id": "short", "reference": "a", "hypothesis": "b"},
                {"utt_id": "long", "reference": "a b c d e f g h i j", "hypothesis": "a b c d e f g h i j"},
            ],
        )
        self.assertEqual(result["counts"], {"H": 10, "S": 1, "D": 0, "I": 0})
        self.assertEqual(result["error_rate"], 0.090909)


class TestMetricsDefinitions(unittest.TestCase):
    def test_empty_ref_and_empty_hyp(self):
        result = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "", "hypothesis": ""}]
        )
        self.assertEqual(result["counts"], {"H": 0, "S": 0, "D": 0, "I": 0})
        self.assertEqual(result["error_rate"], 0.0)
        self.assertEqual(result["mer"], 0.0)
        self.assertEqual(result["wip"], 1.0)
        self.assertEqual(result["wil"], 0.0)

    def test_empty_ref_with_hypothesis(self):
        result = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "!!!", "hypothesis": "noise"}]
        )
        self.assertIsNone(result["error_rate"])
        self.assertEqual(result["mer"], 1.0)
        self.assertEqual(result["wip"], 0.0)
        self.assertEqual(result["wil"], 1.0)
        self.assertIn("EMPTY_REFERENCE", result["diagnostics"])

    def test_deletion_only_has_zero_wip(self):
        result = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "a b c d", "hypothesis": ""}]
        )
        self.assertEqual(result["counts"], {"H": 0, "S": 0, "D": 4, "I": 0})
        self.assertEqual(result["error_rate"], 1.0)
        self.assertEqual(result["mer"], 1.0)
        self.assertEqual(result["wip"], 0.0)
        self.assertEqual(result["wil"], 1.0)


class TestDiagnostics(unittest.TestCase):
    def test_high_deletion_rate(self):
        result = evaluate_asr(
            "word",
            [
                {
                    "utt_id": "u",
                    "reference": "a b c d e f g h i j",
                    "hypothesis": "a b c d e f",
                }
            ],
        )
        self.assertEqual(result["counts"], {"H": 6, "S": 0, "D": 4, "I": 0})
        self.assertEqual(result["error_rate"], 0.4)
        self.assertIn("HIGH_DELETION_RATE", result["diagnostics"])

    def test_no_high_deletion_at_boundary(self):
        result = evaluate_asr(
            "word",
            [
                {
                    "utt_id": "u",
                    "reference": "a b c d e f g h i j",
                    "hypothesis": "a b c d e f g",
                }
            ],
        )
        # D/N_ref = 3/10 = 0.3, strictly greater than 0.3 required.
        self.assertNotIn("HIGH_DELETION_RATE", result["diagnostics"])

    def test_hallucination_thresholds(self):
        # I=3 on a 1-token reference: 3 >= 3 and 3 > 2*1 -> risk.
        result = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "go", "hypothesis": "go a b c"}]
        )
        self.assertIn("HALLUCINATION_RISK", result["diagnostics"])
        # I=2 is below the minimum count.
        result = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "go", "hypothesis": "go a b"}]
        )
        self.assertNotIn("HALLUCINATION_RISK", result["diagnostics"])

    def test_diagnostics_sorted_unique(self):
        result = evaluate_asr(
            "word",
            [
                {"utt_id": "a", "reference": "go", "hypothesis": "go a b c"},
                {"utt_id": "b", "reference": "!!!", "hypothesis": "x y z"},
            ],
        )
        self.assertEqual(result["diagnostics"], ["EMPTY_REFERENCE", "HALLUCINATION_RISK"])
        self.assertEqual(result["diagnostics"], sorted(set(result["diagnostics"])))


class TestConfusions(unittest.TestCase):
    def test_confusion_counts_and_sorting(self):
        result = evaluate_asr(
            "word",
            [
                {"utt_id": "a", "reference": "x y", "hypothesis": "a b"},
                {"utt_id": "b", "reference": "x y", "hypothesis": "a b"},
                {"utt_id": "c", "reference": "q r", "hypothesis": "q"},
            ],
        )
        # (x->a) and (y->b) each occur twice; sorted by (-count, key).
        self.assertEqual(
            result["substitutions"],
            [
                {"ref": "x", "hyp": "a", "count": 2},
                {"ref": "y", "hyp": "b", "count": 2},
            ],
        )
        self.assertEqual(result["deletions"], [{"token": "r", "count": 1}])
        self.assertEqual(result["insertions"], [])

    def test_confusion_tie_break_is_key_order(self):
        result = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "c a", "hypothesis": "d b"}]
        )
        self.assertEqual(
            result["substitutions"],
            [
                {"ref": "a", "hyp": "b", "count": 1},
                {"ref": "c", "hyp": "d", "count": 1},
            ],
        )


class TestFillerAndNormalizationIntegration(unittest.TestCase):
    def test_filler_removal_changes_error_rate(self):
        base = evaluate_asr(
            "word",
            [{"utt_id": "u", "reference": "hello world", "hypothesis": "hello uh world"}],
        )
        cleaned = evaluate_asr(
            "word",
            [{"utt_id": "u", "reference": "hello world", "hypothesis": "hello uh world"}],
            remove_fillers=["uh"],
        )
        self.assertEqual(base["counts"]["I"], 1)
        self.assertEqual(cleaned["counts"]["I"], 0)
        self.assertEqual(cleaned["error_rate"], 0.0)

    def test_diacritics_optional(self):
        plain = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "cafe", "hypothesis": "café"}],
            strip_diacritics=False,
        )
        stripped = evaluate_asr(
            "word", [{"utt_id": "u", "reference": "cafe", "hypothesis": "café"}],
            strip_diacritics=True,
        )
        self.assertEqual(plain["counts"]["S"], 1)
        self.assertEqual(stripped["counts"]["H"], 1)


if __name__ == "__main__":
    unittest.main()
