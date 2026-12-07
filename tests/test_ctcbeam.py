import io
import itertools
import json
import math
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from ctcbeam import CTCDecoder

ROOT = Path(__file__).resolve().parent.parent


def log_sum_exp(values):
    peak = max(values)
    if peak == -math.inf:
        return -math.inf
    return peak + math.log(sum(math.exp(value - peak) for value in values))


def brute_force_prefix_probs(vocab_size, blank_id, logits):
    """Enumerate all V^T frame labelings and aggregate by collapsed prefix."""
    log_frames = []
    for row in logits:
        peak = max(row)
        shift = peak + math.log(sum(math.exp(value - peak) for value in row))
        log_frames.append([value - shift for value in row])
    totals = {}
    for sequence in itertools.product(range(vocab_size), repeat=len(logits)):
        prefix = []
        previous = None
        for token in sequence:
            if token != blank_id and token != previous:
                prefix.append(token)
            previous = token
        prefix = tuple(prefix)
        log_prob = sum(log_frames[t][token] for t, token in enumerate(sequence))
        totals[prefix] = log_sum_exp([totals.get(prefix, -math.inf), log_prob])
    return totals


class BasicCTCTests(unittest.TestCase):
    def test_greedy_dedup(self):
        dec = CTCDecoder(["<blk>", "a", "b"], blank_id=0)
        r = dec.greedy([[0.0, 5.0, 0.0], [0.0, 5.0, 0.0], [0.0, 0.0, 5.0]])
        self.assertEqual(r["tokens"], ["a", "b"])

    def test_greedy_all_blank(self):
        dec = CTCDecoder(["<blk>", "a"], blank_id=0)
        r = dec.greedy([[4.0, 0.0], [4.0, 0.0]])
        self.assertEqual(r["ids"], [])

    def test_greedy_blank_separates_repeats(self):
        dec = CTCDecoder(["a", "b", "<blk>"], blank_id=2)
        r = dec.greedy([[5.0, 0.0, 0.0], [0.0, 0.0, 5.0], [5.0, 0.0, 0.0]])
        self.assertEqual(r["tokens"], ["a", "a"])


class CTCLossTests(unittest.TestCase):
    def setUp(self):
        self.dec = CTCDecoder(["<blk>", "a", "b"], blank_id=0)

    def test_matches_brute_force(self):
        logits = [[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]]
        target = [1, 2, 1]
        totals = brute_force_prefix_probs(3, 0, logits)
        expected = round(-totals[tuple(target)], 6)
        result = self.dec.ctc_loss(logits, target)
        self.assertTrue(result["ok"])
        self.assertEqual(result["loss"], expected)
        self.assertEqual(result["log_prob"], round(-expected, 6))

    def test_numerically_stable_large_logits(self):
        dec = CTCDecoder(["a", "b", "<blk>"], blank_id=2)
        logits = [[1001.0, 1000.0, 1000.5], [1000.2, 1000.0, 1001.0],
                  [1001.5, 1000.0, 1000.1]]
        totals = brute_force_prefix_probs(3, 2, logits)
        result = dec.ctc_loss(logits, [0, 0])
        self.assertTrue(result["ok"])
        self.assertEqual(result["loss"], round(-totals[(0, 0)], 6))

    def test_empty_target_scores_all_blank_path(self):
        logits = [[0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        totals = brute_force_prefix_probs(3, 0, logits)
        result = self.dec.ctc_loss(logits, [])
        self.assertTrue(result["ok"])
        self.assertEqual(result["loss"], round(-totals[()], 6))

    def test_invalid_target(self):
        for target in ([0], [3], [-1], [1.5], [1, 0]):
            result = self.dec.ctc_loss([[0.0, 1.0, 0.0]], target)
            self.assertFalse(result["ok"], target)
            self.assertEqual(result["error_code"], "INVALID_TARGET")
            self.assertIsNone(result["loss"])

    def test_impossible_alignment(self):
        result = self.dec.ctc_loss([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], [1, 1])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "IMPOSSIBLE_ALIGNMENT")


class PrefixBeamSearchTests(unittest.TestCase):
    def test_matches_brute_force_when_beam_covers_all_prefixes(self):
        dec = CTCDecoder(["<blk>", "a", "b"], blank_id=0)
        logits = [[0.0, 1.0, 0.5], [1.0, 0.0, 0.5], [0.0, 2.0, 1.0]]
        totals = brute_force_prefix_probs(3, 0, logits)
        result = dec.prefix_beam_search(logits, beam_width=len(totals))
        self.assertTrue(result["ok"])
        expected = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
        self.assertEqual(len(result["beams"]), len(expected))
        for beam, (prefix, log_prob) in zip(result["beams"], expected):
            self.assertEqual(tuple(beam["ids"]), prefix)
            self.assertEqual(beam["log_prob"], round(log_prob, 6))

    def test_sorted_by_prob_then_ids(self):
        dec = CTCDecoder(["<blk>", "a", "b"], blank_id=0)
        logits = [[0.0, 1.0, 1.0], [0.0, 1.0, 1.0]]
        result = dec.prefix_beam_search(logits, 6)
        keys = [(-beam["log_prob"], beam["ids"]) for beam in result["beams"]]
        self.assertEqual(keys, sorted(keys))

    def test_invalid_beam_width_rejected(self):
        dec = CTCDecoder(["<blk>", "a"], blank_id=0)
        for bad in (0, -1, 1.5, True):
            with self.assertRaises(ValueError):
                dec.prefix_beam_search([[0.0, 1.0]], bad)


class RegressionFixtureTests(unittest.TestCase):
    def test_fixture_output_matches_expected_file(self):
        import ctcbeam_check

        fixture = ROOT / "fixtures" / "regression_ctcbeam.json"
        expected = ROOT / "fixtures" / "regression_ctcbeam.expected.json"
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            exit_code = ctcbeam_check.main([str(fixture)])
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(buffer.getvalue()), json.loads(expected.read_text()))

    def test_fixture_cross_checked_by_brute_force(self):
        payload = json.loads((ROOT / "fixtures" / "regression_ctcbeam.json").read_text())
        dec = CTCDecoder(payload["vocab"], payload["blank_id"])
        for operation in payload["operations"]:
            logits = operation["logits"]
            totals = brute_force_prefix_probs(
                len(payload["vocab"]), payload["blank_id"], logits
            )
            if operation["op"] == "ctc_loss" and operation["target"] == [1, 2, 1]:
                result = dec.ctc_loss(logits, operation["target"])
                self.assertEqual(result["loss"], round(-totals[(1, 2, 1)], 6))
            if operation["op"] == "prefix_beam_search":
                # beam_width 3 prunes, but the top beam must match brute force top-1
                best = max(totals, key=totals.get)
                result = dec.prefix_beam_search(logits, operation["beam_width"])
                self.assertEqual(tuple(result["beams"][0]["ids"]), best)


if __name__ == "__main__":
    unittest.main()
