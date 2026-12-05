import unittest

from tokalign import TokAligner, run_scenario
from tokalign.aligner import normalize_with_offsets, pretokenize


def _codes(issues):
    return [i["code"] for i in issues]


class NormalizationOffsetTests(unittest.TestCase):
    def test_nfkc_ligature_expansion_shares_span(self):
        units = normalize_with_offsets("ﬁ", nfkc=True)
        self.assertEqual([(c, s, e) for c, s, e in units], [
            ("f", 0, 1),
            ("i", 0, 1),
        ])

    def test_nfkc_combining_mark_folding_shares_span(self):
        units = normalize_with_offsets("é", nfkc=True)
        self.assertEqual(len(units), 1)
        ch, start, end = units[0]
        self.assertEqual(ch, "é")
        self.assertEqual((start, end), (0, 2))

    def test_strip_accents_keeps_source_span(self):
        # Without NFKC the base char keeps its own span; the dropped mark's
        # span simply disappears from the normalized stream.
        units = normalize_with_offsets("àb", strip_accents=True)
        self.assertEqual([(c, s, e) for c, s, e in units], [
            ("a", 0, 1),
            ("b", 2, 3),
        ])
        # After NFKC folding, the surviving base inherits the whole group.
        units = normalize_with_offsets("àb", nfkc=True, strip_accents=True)
        self.assertEqual([(c, s, e) for c, s, e in units], [
            ("a", 0, 2),
            ("b", 2, 3),
        ])

    def test_lowercase_expansion_inherits_span(self):
        # U+0130 lowercases to "i" + U+0307; both chars map back to one point.
        units = normalize_with_offsets("İ", lowercase=True)
        self.assertEqual([(c, s, e) for c, s, e in units], [
            ("i", 0, 1),
            ("̇", 0, 1),
        ])

    def test_pipeline_order_nfkc_then_lower(self):
        units = normalize_with_offsets("ﬁ", nfkc=True, lowercase=True)
        self.assertEqual("".join(c for c, _s, _e in units), "fi")
        self.assertTrue(all(s == 0 and e == 1 for _c, s, e in units))

    def test_pretokenize_splits_punctuation_and_cjk(self):
        units = normalize_with_offsets("北京!")
        pretokens = pretokenize(units)
        self.assertEqual([(p[1], p[2]) for p in pretokens], [
            (0, 1), (1, 2), (2, 3),
        ])
        units = normalize_with_offsets("a,b")
        spans = [(p[1], p[2]) for p in pretokenize(units)]
        self.assertEqual(spans, [(0, 1), (1, 2), (2, 3)])

    def test_whitespace_is_skipped_not_tokenized(self):
        units = normalize_with_offsets("a  b\tc")
        self.assertEqual(len(pretokenize(units)), 3)


class TokenizeTests(unittest.TestCase):
    def test_ascii_wordpiece_and_bio(self):
        vocab = ["hello", "play", "##ing", "world"]
        ops = [
            {"op": "tokenize", "text": "hello playing world"},
            {"op": "align_entities", "text": "hello playing world",
             "entities": [{"start": 6, "end": 13, "label": "ACT"}],
             "scheme": "BIO"},
        ]
        res = run_scenario(vocab, "##", "[UNK]", ops)
        self.assertEqual([t["token"] for t in res[0]["tokens"]],
                         ["hello", "play", "##ing", "world"])
        self.assertEqual(res[1]["tags"], ["O", "B-ACT", "I-ACT", "O"])

    def test_ligature_offsets_never_drift(self):
        eng = TokAligner(["fi", "##nan", "##ce"])
        res = eng.tokenize("ﬁnance", nfkc=True)
        self.assertEqual(
            [(t["token"], t["offset"]) for t in res["tokens"]],
            [("fi", [0, 1]), ("##nan", [1, 4]), ("##ce", [4, 6])],
        )
        for t in res["tokens"]:
            self.assertLessEqual(t["offset"][1], len("ﬁnance"))

    def test_composed_accent_word_span(self):
        eng = TokAligner(["café"])
        res = eng.tokenize("café", nfkc=True)
        self.assertEqual(len(res["tokens"]), 1)
        self.assertEqual(res["tokens"][0]["token"], "café")
        self.assertEqual(res["tokens"][0]["offset"], [0, 5])

    def test_cjk_and_punctuation_are_independent_tokens(self):
        eng = TokAligner(["北", "京", "!"])
        res = eng.tokenize("北京!")
        self.assertEqual(
            [(t["token"], t["offset"]) for t in res["tokens"]],
            [("北", [0, 1]), ("京", [1, 2]), ("!", [2, 3])],
        )

    def test_partial_wordpiece_mismatch_falls_back_whole_word_unk(self):
        # "un" matches, but no continuing piece covers "knownz": the whole
        # pre-token must collapse into one UNK with the full word span.
        eng = TokAligner(["un", "##known"])
        res = eng.tokenize("unknownz")
        self.assertEqual(len(res["tokens"]), 1)
        self.assertEqual(res["tokens"][0]["token"], "[UNK]")
        self.assertEqual(res["tokens"][0]["offset"], [0, len("unknownz")])

    def test_successful_piece_chain_does_not_emit_unk(self):
        eng = TokAligner(["un", "##knownz"])
        res = eng.tokenize("unknownz")
        self.assertEqual([t["token"] for t in res["tokens"]],
                         ["un", "##knownz"])

    def test_lowercase_expansion_piece_span(self):
        eng = TokAligner(["i", "i̇", "##stan", "##bul"])
        res = eng.tokenize("İstanbul", lowercase=True)
        self.assertEqual(
            [(t["token"], t["offset"]) for t in res["tokens"]],
            [("i̇", [0, 1]), ("##stan", [1, 5]), ("##bul", [5, 8])],
        )

    def test_special_tokens(self):
        eng = TokAligner(["a"])
        res = eng.tokenize("a", add_special_tokens=True)
        self.assertEqual(
            [(t["token"], t["offset"], t["is_special"]) for t in res["tokens"]],
            [("[CLS]", [0, 0], True), ("a", [0, 1], False),
             ("[SEP]", [0, 0], True)],
        )


class AlignEntityDiagnosticTests(unittest.TestCase):
    TEXT = "ab cd"   # tokens: ab[0,2), cd[3,5); space occupies [2,3)

    def _eng(self):
        return TokAligner(["ab", "cd"])

    def test_out_of_bounds_variants(self):
        res = self._eng().align_entities(
            self.TEXT,
            [
                {"start": -1, "end": 2, "label": "X"},
                {"start": 3, "end": 9, "label": "Y"},
                {"start": 2, "end": 2, "label": "Z"},
            ],
            scheme="BIO",
        )
        self.assertEqual(_codes(res["issues"]),
                         ["OUT_OF_BOUNDS", "OUT_OF_BOUNDS", "OUT_OF_BOUNDS"])
        self.assertEqual([i["index"] for i in res["issues"]], [0, 1, 2])
        self.assertTrue(all(t == "O" for t in res["tags"]))

    def test_overlapping_entities_skips_later(self):
        res = self._eng().align_entities(
            self.TEXT,
            [
                {"start": 0, "end": 2, "label": "X"},
                {"start": 1, "end": 4, "label": "Y"},
            ],
            scheme="BIO",
        )
        self.assertEqual(_codes(res["issues"]), ["OVERLAPPING_ENTITIES"])
        self.assertEqual(res["issues"][0]["index"], 1)
        self.assertEqual(res["tags"], ["B-X", "O"])

    def test_overlap_detection_sorts_entities_first(self):
        # Input order is reversed; overlap must still be detected after
        # sorting by (start, end), with indices pointing to the originals.
        res = self._eng().align_entities(
            self.TEXT,
            [
                {"start": 1, "end": 4, "label": "Y"},
                {"start": 0, "end": 2, "label": "X"},
            ],
            scheme="BIO",
        )
        self.assertEqual(_codes(res["issues"]), ["OVERLAPPING_ENTITIES"])
        self.assertEqual(res["issues"][0]["index"], 0)

    def test_token_conflict_then_unmatched(self):
        # Non-overlapping entity spans can still claim the same token under
        # the partial policy.  The whitespace gap [2,3) matches no token;
        # [4,5) partially overlaps cd[3,5) and wins it; then a later entity
        # [3,4) also partially overlaps cd but the token is already occupied,
        # so it gets TOKEN_CONFLICT and remains unmatched.
        res = self._eng().align_entities(
            self.TEXT,
            [
                {"start": 0, "end": 2, "label": "X"},
                {"start": 2, "end": 3, "label": "GAP"},
                {"start": 4, "end": 5, "label": "Z"},
                {"start": 3, "end": 4, "label": "W"},
            ],
            scheme="BIO", overlap_policy="partial",
        )
        self.assertEqual(_codes(res["issues"]), [
            "UNMATCHED_ENTITY",          # GAP covers whitespace only
            "MISALIGNED_BOUNDARY",       # Z only covers part of cd
            "TOKEN_CONFLICT",            # W wants occupied cd token
            "UNMATCHED_ENTITY",          # W ends up with no token
        ])
        conflict = next(i for i in res["issues"] if i["code"] == "TOKEN_CONFLICT")
        self.assertEqual(conflict["index"], 1)  # token index of cd

    def test_misaligned_boundary(self):
        # Entity [0,1) strictly contains no full token (ab spans [0,2)):
        # strict matching leaves it unmatched, while a wider entity that only
        # partially covers a token reports the boundary mismatch below.
        res = self._eng().align_entities(
            self.TEXT,
            [{"start": 0, "end": 4, "label": "X"}],
            scheme="BIO",
        )
        self.assertEqual(_codes(res["issues"]), ["MISALIGNED_BOUNDARY"])
        self.assertEqual(res["tags"], ["B-X", "O"])

    def test_unmatched_entity_on_whitespace_span(self):
        res = self._eng().align_entities(
            self.TEXT,
            [{"start": 2, "end": 3, "label": "GAP"}],
            scheme="BIO",
        )
        self.assertEqual(_codes(res["issues"]), ["UNMATCHED_ENTITY"])

    def test_partial_policy_matches_crossing_tokens(self):
        # [1,4) strictly contains neither token, but partially overlaps ab
        # [0,2) and cd [3,5); partial policy accepts both.
        res = self._eng().align_entities(
            self.TEXT,
            [{"start": 1, "end": 4, "label": "X"}],
            scheme="BIO", overlap_policy="partial",
        )
        self.assertEqual(_codes(res["issues"]), ["MISALIGNED_BOUNDARY"])
        self.assertEqual(res["tags"], ["B-X", "I-X"])

    def test_bioes_single_and_multi_token_tags(self):
        single = self._eng().align_entities(
            self.TEXT, [{"start": 0, "end": 2, "label": "X"}],
            scheme="BIOES",
        )
        self.assertEqual(single["tags"][0], "S-X")

        multi = self._eng().align_entities(
            self.TEXT, [{"start": 0, "end": 5, "label": "X"}],
            scheme="BIOES", overlap_policy="partial",
        )
        self.assertEqual(multi["tags"], ["B-X", "E-X"])

    def test_special_tokens_keep_special_tag(self):
        eng = TokAligner(["ab"])
        res = eng.align_entities(
            "ab", [{"start": 0, "end": 2, "label": "X"}],
            scheme="BIO", add_special_tokens=True,
        )
        self.assertEqual(res["tags"], ["SPECIAL", "B-X", "SPECIAL"])


class DecodeTagDiagnosticTests(unittest.TestCase):
    def test_basic_decode_bio(self):
        ops = [{
            "op": "decode_tags", "text": "New York",
            "offsets": [[0, 3], [4, 8]],
            "tags": ["B-LOC", "I-LOC"], "scheme": "BIO",
        }]
        res = run_scenario(["new"], "##", "[UNK]", ops)
        self.assertEqual(res[0]["entities"],
                         [{"start": 0, "end": 8, "label": "LOC",
                           "text": "New York"}])
        self.assertEqual(res[0]["issues"], [])

    def test_bioes_illegal_o_interrupt_and_dangling_i(self):
        eng = TokAligner([])
        res = eng.decode_tags(
            "Alice visited Paris",
            [[0, 5], [6, 13], [14, 19]],
            ["B-PER", "O", "I-LOC"],
            "BIOES",
        )
        self.assertEqual(
            [(e["label"], e["start"], e["end"]) for e in res["entities"]],
            [("PER", 0, 5), ("LOC", 14, 19)],
        )
        self.assertEqual(_codes(res["issues"]),
                         ["ILLEGAL_TRANSITION"] * 3)
        self.assertEqual([i["index"] for i in res["issues"]], [1, 2, 2])

    def test_bioes_unclosed_entity_at_end(self):
        res = TokAligner([]).decode_tags(
            "ab", [[0, 1], [1, 2]], ["B-X", "I-X"], "BIOES",
        )
        self.assertEqual(len(res["entities"]), 1)
        self.assertEqual(_codes(res["issues"]), ["ILLEGAL_TRANSITION"])
        self.assertEqual(res["issues"][0]["index"], 1)

    def test_bio_scheme_lenient_about_unclosed_entities(self):
        res = TokAligner([]).decode_tags(
            "ab", [[0, 1], [1, 2]], ["B-X", "I-X"], "BIO",
        )
        self.assertEqual(res["issues"], [])
        self.assertEqual(len(res["entities"]), 1)

    def test_bio_still_flags_i_without_active_entity(self):
        res = TokAligner([]).decode_tags(
            "ab", [[0, 1], [1, 2]], ["O", "I-X"], "BIO",
        )
        self.assertEqual(_codes(res["issues"]), ["ILLEGAL_TRANSITION"])
        self.assertEqual(res["entities"][0]["start"], 1)

    def test_special_tokens_are_skipped(self):
        res = TokAligner([]).decode_tags(
            "ab", [[0, 0], [0, 1], [0, 0], [1, 2], [1, 2]],
            ["SPECIAL", "B-X", "SPECIAL", "I-X", "E-X"],
            "BIOES",
        )
        self.assertEqual(res["issues"], [])
        self.assertEqual(len(res["entities"]), 1)
        self.assertEqual(res["entities"][0]["text"], "ab")

    def test_b_while_open_force_closes_in_bioes(self):
        res = TokAligner([]).decode_tags(
            "ab", [[0, 1], [1, 2]], ["B-A", "B-B"], "BIOES",
        )
        # One issue when B-B force-closes A, one when B stays open at EoS.
        self.assertEqual(_codes(res["issues"]),
                         ["ILLEGAL_TRANSITION", "ILLEGAL_TRANSITION"])
        self.assertEqual([e["label"] for e in res["entities"]], ["A", "B"])

    def test_s_tag_self_closes(self):
        res = TokAligner([]).decode_tags(
            "a", [[0, 1]], ["S-X"], "BIOES",
        )
        self.assertEqual(res["issues"], [])
        self.assertEqual(res["entities"][0]["end"], 1)

    def test_e_without_active_entity(self):
        res = TokAligner([]).decode_tags(
            "a", [[0, 1]], ["E-X"], "BIOES",
        )
        self.assertEqual(_codes(res["issues"]), ["ILLEGAL_TRANSITION"])
        self.assertEqual(len(res["entities"]), 1)

    def test_malformed_tags_are_diagnosed(self):
        res = TokAligner([]).decode_tags(
            "ab", [[0, 1], [1, 2]], ["BARE", "Z-X"], "BIOES",
        )
        self.assertEqual(_codes(res["issues"]),
                         ["ILLEGAL_TRANSITION", "ILLEGAL_TRANSITION"])
        self.assertEqual(res["entities"], [])


if __name__ == "__main__":
    unittest.main()
