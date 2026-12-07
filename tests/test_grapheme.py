# -*- coding: utf-8 -*-
"""UAX #29 (Unicode 15.1) grapheme cluster rule coverage."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import grapheme  # noqa: E402

PROPS = grapheme.load_properties()
ZWJ = "‍"
ZWNJ = "‌"


def clusters_of(text):
    return grapheme.grapheme_clusters(text, PROPS)


def texts_of(text):
    return [cluster["text"] for cluster in clusters_of(text)]


class SegmentationRulesTests(unittest.TestCase):
    def test_gb3_crlf_is_one_cluster(self):
        self.assertEqual(texts_of("a\r\nb"), ["a", "\r\n", "b"])

    def test_gb4_gb5_controls_break(self):
        self.assertEqual(texts_of("a\tb\rc\nd"),
                         ["a", "\t", "b", "\r", "c", "\n", "d"])
        self.assertEqual(texts_of("\r\r\n\n"), ["\r", "\r\n", "\n"])

    def test_gb6_gb7_gb8_hangul_jamo(self):
        lead, vowel, tail = "ᄀ", "ᅡ", "ᆨ"
        self.assertEqual(texts_of(lead + vowel + tail), [lead + vowel + tail])
        self.assertEqual(texts_of(lead + lead + vowel + tail),
                         [lead + lead + vowel + tail])
        self.assertEqual(texts_of(lead + vowel + vowel + tail + tail),
                         [lead + vowel + vowel + tail + tail])

    def test_lv_lvt_derived_and_combining(self):
        # 가 is an LV syllable (no trailing T); 각 carries a T and is LVT.
        ga, gag = "가", "각"
        self.assertEqual(PROPS.gcb(ord(ga)), "LV")
        self.assertEqual(PROPS.gcb(ord(gag)), "LVT")
        tail = "ᆨ"
        self.assertEqual(texts_of(ga + tail), [ga + tail])       # GB7 LV x T
        self.assertEqual(texts_of(gag + tail), [gag + tail])     # GB8 LVT x T
        self.assertEqual(texts_of(gag + gag), [gag, gag])        # LVT x LVT breaks

    def test_gb9_extend_and_zwj(self):
        e_acute = "e" + "́"
        self.assertEqual(texts_of(e_acute + "z"), [e_acute, "z"])
        self.assertEqual(texts_of("a" + ZWJ + "b"), ["a" + ZWJ, "b"])

    def test_gb9a_spacing_mark(self):
        # U+0903 DEVANAGARI SIGN VISARGA has GCB SpacingMark.
        spacing = "ः"
        self.assertEqual(PROPS.gcb(ord(spacing)), "SpacingMark")
        self.assertEqual(texts_of("क" + spacing), ["क" + spacing])

    def test_gb9b_prepend(self):
        # U+0600 ARABIC NUMBER SIGN has GCB Prepend.
        prepend = "؀"
        self.assertEqual(PROPS.gcb(ord(prepend)), "Prepend")
        self.assertEqual(texts_of(prepend + "a" + "b"), [prepend + "a", "b"])
        # GB4/GB5 take precedence: Prepend cannot swallow a control.
        self.assertEqual(texts_of(prepend + "\t"), [prepend, "\t"])

    def test_gb9c_indic_conjunct_needs_linker(self):
        ka, virama, ksa = "क", "्", "ष"
        # Conjunct without a blocker stays one cluster (Consonant Extend* Linker x Consonant).
        self.assertEqual(texts_of(ka + virama + ksa), [ka + virama + ksa])
        # A ZWNJ (GCB Control/Extend? here Control) breaks the Linker chain.
        self.assertEqual(texts_of(ka + virama + ZWNJ + ksa),
                         [ka + virama + ZWNJ, ksa])

    def test_gb11_emoji_zwj_sequences(self):
        # Woman health worker: 👩 + 🏽 + ZWJ + ⚕ + VS16
        health_worker = "👩🏽‍⚕️"
        self.assertEqual(texts_of(health_worker), [health_worker])
        # Heart on fire: ❤ + VS16 + ZWJ + 🔥
        fire_heart = "❤️‍🔥"
        self.assertEqual(texts_of(fire_heart), [fire_heart])
        # ZWJ between non-pictographic code points must not merge.
        self.assertEqual(texts_of("a" + ZWJ + "b"), ["a" + ZWJ, "b"])
        # Two plain pictographic emoji without ZWJ break apart.
        self.assertEqual(texts_of("😀😀"), ["😀", "😀"])

    def test_gb11_extend_star_variants(self):
        # 👶 + 🏼 (Extend) + ZWJ + 🎓 (Extended_Pictographic)
        self.assertEqual(texts_of("👶🏼‍🎓"), ["👶🏼‍🎓"])

    def test_gb12_gb13_regional_indicators(self):
        flag_sg = "🇸🇬"
        self.assertEqual(texts_of(flag_sg), [flag_sg])
        self.assertEqual(texts_of("🇸🇬🇸"), [flag_sg, "🇸"])
        self.assertEqual(texts_of("🇸🇬🇸🇬"), [flag_sg, flag_sg])
        self.assertEqual(texts_of("a" + flag_sg + "b"), ["a", flag_sg, "b"])

    def test_keycap_and_variation_selector(self):
        # Digit 1 + VS16 + combining enclosing keycap (Extend).
        keycap = "1️⃣"
        self.assertEqual(texts_of(keycap), [keycap])

    def test_empty_text(self):
        self.assertEqual(clusters_of(""), [])

    def test_span_coordinates_tile_text(self):
        text = "A👩🏽‍⚕️क्‍षé🇸🇬"
        result = clusters_of(text)
        self.assertEqual("".join(item["text"] for item in result), text)
        raw = text.encode("utf-8")
        self.assertEqual(result[0]["byte_start"], 0)
        self.assertEqual(result[-1]["byte_end"], len(raw))
        for earlier, later in zip(result, result[1:]):
            self.assertEqual(earlier["cp_end"], later["cp_start"])
            self.assertEqual(earlier["byte_end"], later["byte_start"])
        for item in result:
            self.assertEqual(text[item["cp_start"]:item["cp_end"]], item["text"])
            self.assertEqual(len(item["text"].encode("utf-8")),
                             item["byte_end"] - item["byte_start"])


class SliceTests(unittest.TestCase):
    def setUp(self):
        self.text = "a🇸🇬c"  # clusters: a, flag, c

    def slice(self, **kwargs):
        operation = {"op": "slice"}
        operation.update(kwargs)
        return grapheme.perform(clusters_of(self.text), self.text,
                                operation, PROPS)["text"]

    def test_open_and_negative_ends(self):
        self.assertEqual(self.slice(start=1), "🇸🇬c")
        self.assertEqual(self.slice(end=-1), "a🇸🇬")
        self.assertEqual(self.slice(start=1, end=-1), "🇸🇬")
        self.assertEqual(self.slice(start=None, end=None), self.text)
        self.assertEqual(self.slice(start=-2, end=10), "🇸🇬c")
        self.assertEqual(self.slice(start=2, end=1), "")

    def test_invalid_index(self):
        for bad in (1.5, "1", True):
            with self.assertRaises(grapheme.PreviewError) as caught:
                self.slice(start=bad)
            self.assertEqual(str(caught.exception), "INVALID_INDEX")


class TruncateTests(unittest.TestCase):
    def test_full_text_when_within_budget(self):
        text = "ab"
        result = grapheme._truncate(
            text, clusters_of(text),
            {"op": "truncate", "max_clusters": 5, "max_bytes": 5,
             "ellipsis": "…"}, PROPS)
        self.assertEqual(result,
                         {"op": "truncate", "text": "ab", "truncated": False})

    def test_cluster_budget_with_ellipsis(self):
        text = "abcd"
        result = grapheme._truncate(
            text, clusters_of(text),
            {"op": "truncate", "max_clusters": 3, "ellipsis": "…"}, PROPS)
        self.assertEqual(result["text"], "ab…")
        self.assertTrue(result["truncated"])

    def test_byte_budget_keeps_whole_clusters(self):
        text = "aé🇸🇬"  # bytes: 1 + 2 (e + combining acute) + 8 flag = 11
        result = grapheme._truncate(
            text, clusters_of(text),
            {"op": "truncate", "max_bytes": 6, "ellipsis": "…"}, PROPS)
        # Ellipsis costs 3 bytes, leaving 3: 'a' (1) and 'é' (2) fit, the
        # 8-byte flag does not, and it must never be split.
        self.assertEqual(result["text"], "aé…")
        self.assertEqual(len(result["text"].encode("utf-8")), 6)
        # A tighter 5-byte budget leaves 2 after the ellipsis: only 'a' fits.
        tight = grapheme._truncate(
            text, clusters_of(text),
            {"op": "truncate", "max_bytes": 5, "ellipsis": "…"}, PROPS)
        self.assertEqual(tight["text"], "a…")
        self.assertEqual(len(tight["text"].encode("utf-8")), 4)

    def test_ellipsis_dropped_when_it_overruns_budget(self):
        text = "abcd"
        result = grapheme._truncate(
            text, clusters_of(text),
            {"op": "truncate", "max_bytes": 2, "ellipsis": "…"}, PROPS)
        # '…' alone needs 3 bytes > 2, so the ellipsis is omitted.
        self.assertEqual(result,
                         {"op": "truncate", "text": "ab", "truncated": True})

    def test_zero_budget(self):
        text = "ab"
        result = grapheme._truncate(
            text, clusters_of(text),
            {"op": "truncate", "max_clusters": 0}, PROPS)
        self.assertEqual(result["text"], "")
        self.assertTrue(result["truncated"])
        result = grapheme._truncate(
            text, clusters_of(text), {"op": "truncate", "max_bytes": 0}, PROPS)
        self.assertEqual(result["text"], "")

    def test_empty_text_is_not_truncated(self):
        result = grapheme._truncate(
            "", [], {"op": "truncate", "max_clusters": 1}, PROPS)
        self.assertEqual(result,
                         {"op": "truncate", "text": "", "truncated": False})

    def test_invalid_budgets(self):
        operations = (
            {"op": "truncate"},
            {"op": "truncate", "max_clusters": -1},
            {"op": "truncate", "max_bytes": 1.5},
            {"op": "truncate", "max_clusters": True},
            {"op": "truncate", "max_bytes": 1, "ellipsis": 3},
        )
        for operation in operations:
            with self.assertRaises(grapheme.PreviewError) as caught:
                grapheme._truncate("abc", clusters_of("abc"), operation, PROPS)
            self.assertEqual(str(caught.exception), "INVALID_BUDGET")

    def test_surrogate_ellipsis(self):
        with self.assertRaises(grapheme.PreviewError) as caught:
            grapheme._truncate(
                "abc", clusters_of("abc"),
                {"op": "truncate", "max_clusters": 1, "ellipsis": "\ud83d"},
                PROPS)
        self.assertEqual(str(caught.exception), "SURROGATE")


class ReplayErrorTests(unittest.TestCase):
    def expect_code(self, request, code):
        with self.assertRaises(grapheme.PreviewError) as caught:
            grapheme.replay(request)
        self.assertEqual(str(caught.exception), code)

    def test_bad_fixture_shapes(self):
        self.expect_code([], "BAD_FIXTURE")
        self.expect_code({}, "BAD_FIXTURE")
        self.expect_code({"text": "a"}, "BAD_FIXTURE")

    def test_invalid_text(self):
        self.expect_code({"text": 5, "operations": []}, "INVALID_TEXT")
        self.expect_code({"text": None, "operations": []}, "INVALID_TEXT")

    def test_surrogate_text(self):
        self.expect_code({"text": "a\ud800b", "operations": []}, "SURROGATE")

    def test_invalid_op(self):
        base = {"text": "a"}
        self.expect_code(dict(base, operations=[{"op": "frobnicate"}]),
                         "INVALID_OP")
        self.expect_code(dict(base, operations=["split"]), "INVALID_OP")
        self.expect_code(dict(base, operations=[{}]), "INVALID_OP")


class CliTests(unittest.TestCase):
    def run_cli(self, payload):
        root = Path(__file__).resolve().parent.parent
        fixture = root / "fixtures" / "_tmp_case.json"
        fixture.write_text(json.dumps(payload), encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-B", "grapheme_check.py", str(fixture)],
                capture_output=True, text=True, cwd=root)
        finally:
            fixture.unlink()
        return proc, json.loads(proc.stdout)

    def test_success_exit_zero_and_error_exit_one(self):
        proc, report = self.run_cli(
            {"text": "a", "operations": [{"op": "count"}]})
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(report["results"][0], {"op": "count", "count": 1})
        proc, report = self.run_cli({"text": 5, "operations": []})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(report, {"error": {"code": "INVALID_TEXT"}})

    def test_surrogate_via_escape(self):
        proc, report = self.run_cli({"text": "a\ud83e", "operations": []})
        self.assertEqual(report, {"error": {"code": "SURROGATE"}})


if __name__ == "__main__":
    unittest.main()
