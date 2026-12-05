import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Allow ``import piiguard`` / ``import piiguard_check`` regardless of the
# directory the test runner is invoked from.
sys.path.insert(0, str(ROOT))

from piiguard import detect_pii, redact_pii, restore_pii, run_operations  # noqa: E402
from piiguard.guard import _arbitrate  # noqa: E402
import piiguard_check  # noqa: E402

FIXTURES = ROOT / "fixtures"

CN_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
CN_CHECK_CODES = "10X98765432"


def make_cn_id(body17):
    """Build a checksum-valid 18-digit CN_ID from its first 17 digits."""
    remainder = sum(int(d) * w for d, w in zip(body17, CN_WEIGHTS)) % 11
    return body17 + CN_CHECK_CODES[remainder]


class TestBasicContract(unittest.TestCase):
    def test_basic_detect_email_and_phone(self):
        res = detect_pii("contact alice@example.com or 13812345678")
        self.assertEqual(res["op"], "detect")
        self.assertEqual(res["count"], 2)
        self.assertEqual([e["type"] for e in res["entities"]], ["EMAIL", "CN_PHONE"])

    def test_basic_redact_and_restore(self):
        red = redact_pii("call 13812345678")
        self.assertIn("<<PII:CN_PHONE:1>>", red["text"])
        self.assertEqual(red["vault"], {"<<PII:CN_PHONE:1>>": "13812345678"})
        back = restore_pii(red["text"], red["vault"])
        self.assertEqual(back["text"], "call 13812345678")
        self.assertEqual(back["restored_count"], 1)

    def test_types_filter_and_unknown_type_ignored(self):
        text = "alice@example.com 13812345678 10.0.1.5"
        only_email = detect_pii(text, types=["EMAIL"])
        self.assertEqual([e["type"] for e in only_email["entities"]], ["EMAIL"])
        nothing = detect_pii(text, types=["NOT_A_TYPE"])
        self.assertEqual(nothing["entities"], [])
        all_types = detect_pii(text)
        self.assertEqual(len(all_types["entities"]), 3)


class TestCnIdValidation(unittest.TestCase):
    VALID = "110101199205180008"  # GB 11643 valid (region 110101, 1992-05-18, check 8)
    INVALID_LEAP = "110105190002291239"  # 1900-02-29 does not exist (1900 not leap)

    def test_fixture_valid_id_detected(self):
        res = detect_pii(f"证件 {self.VALID}")
        self.assertEqual(res["count"], 1)
        ent = res["entities"][0]
        self.assertEqual(ent["type"], "CN_ID")
        self.assertEqual(ent["value"], self.VALID)
        self.assertEqual((ent["start"], ent["end"]), (3, 21))

    def test_invalid_leap_day_rejected(self):
        self.assertEqual(detect_pii(f"伪造 {self.INVALID_LEAP}")["entities"], [])

    def test_bad_checksum_rejected(self):
        self.assertEqual(detect_pii("110101199205180009")["entities"], [])

    def test_bad_province_code_rejected(self):
        self.assertEqual(detect_pii("990101199205180008")["entities"], [])
        self.assertEqual(detect_pii("100101199205180008")["entities"], [])

    def test_year_out_of_scope_rejected(self):
        # 1899 is outside the contracted 1900..2099 window (checksum may be
        # valid for the body, the year gate still rejects).
        old = make_cn_id("11010118990518000")
        self.assertEqual(detect_pii(old)["entities"], [])

    def test_checksum_x_upper_and_lower_accepted(self):
        x_id = make_cn_id("11010119920518018")  # check code happens to be X
        self.assertTrue(x_id.endswith("X"))
        self.assertEqual(len(detect_pii(x_id)["entities"]), 1)
        lower = detect_pii(x_id.lower())
        self.assertEqual(lower["count"], 1)
        self.assertEqual(lower["entities"][0]["value"], x_id.lower())

    def test_leap_day_2000_and_1992_accepted(self):
        id_2000 = make_cn_id("11010120000229001")  # 2000 is a leap year
        self.assertEqual(detect_pii(id_2000)["count"], 1)
        id_1992 = make_cn_id("11010119920229001")  # 1992 is a leap year
        self.assertEqual(detect_pii(id_1992)["count"], 1)

    def test_not_truncated_from_long_digit_run(self):
        res = detect_pii("编号 11010119920518000899 结束")
        self.assertEqual(res["entities"], [])

    def test_does_not_match_non_digit_suffix(self):
        self.assertEqual(detect_pii(self.VALID + "X")["entities"], [])


class TestBankCardValidation(unittest.TestCase):
    VALID_DASH = "4532-0151-1283-0366"   # 16 digits, Luhn valid
    FAKE_DASH = "4532-0151-1283-0367"    # last digit altered -> Luhn fail

    def test_grouped_dash_card_detected_with_full_span(self):
        res = detect_pii(f"卡号 {self.VALID_DASH}")
        self.assertEqual(res["count"], 1)
        ent = res["entities"][0]
        self.assertEqual(ent["type"], "BANK_CARD")
        self.assertEqual(ent["value"], self.VALID_DASH)
        self.assertEqual((ent["start"], ent["end"]), (3, 22))

    def test_grouped_space_card_detected(self):
        res = detect_pii("4532 0151 1283 0366")
        self.assertEqual([e["type"] for e in res["entities"]], ["BANK_CARD"])
        self.assertEqual(res["entities"][0]["value"], "4532 0151 1283 0366")

    def test_luhn_invalid_grouped_card_rejected(self):
        self.assertEqual(detect_pii(self.FAKE_DASH)["entities"], [])

    def test_pure_digit_card_requires_luhn(self):
        # 16-digit Luhn-valid card in compact form.
        self.assertEqual(
            detect_pii("4532015112830366")["entities"][0]["type"], "BANK_CARD"
        )
        self.assertEqual(detect_pii("4532015112830367")["entities"], [])

    def test_length_bounds(self):
        # 12 digits too short even if shape-like.
        self.assertEqual(detect_pii("453201511283")["entities"], [])
        # 20-digit run exceeds 13..19 and is an isolated longer identifier.
        self.assertEqual(detect_pii("45320151128303660000")["entities"], [])

    def test_longer_grouped_run_not_truncated(self):
        self.assertEqual(
            detect_pii("9999-4532-0151-1283-0366")["entities"], []
        )

    def test_no_consecutive_separators_required(self):
        # "1234--5678" is not a well-formed grouped card; the loose fragments
        # are below the digit threshold / fail Luhn.
        self.assertEqual(detect_pii("4532--0151--1283--0366")["entities"], [])


class TestCnPhone(unittest.TestCase):
    def test_bare_mobile(self):
        ent = detect_pii("手机 13812345678")["entities"][0]
        self.assertEqual(ent["type"], "CN_PHONE")
        self.assertEqual(ent["value"], "13812345678")

    def test_grouped_with_dashes(self):
        res = detect_pii("call 139-8765-4321 now")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["value"], "139-8765-4321")

    def test_country_prefix_with_separators_full_span(self):
        text = "手机 +86 139-8765-4321。"
        ent = detect_pii(text)["entities"][0]
        self.assertEqual(ent["type"], "CN_PHONE")
        self.assertEqual(ent["value"], "+86 139-8765-4321")
        self.assertEqual(text[ent["start"]:ent["end"]], "+86 139-8765-4321")

    def test_86_prefix_compact(self):
        res = detect_pii("8613812345678", types=["CN_PHONE"])
        self.assertEqual(res["entities"][0]["value"], "8613812345678")

    def test_prefix_plus_compact(self):
        ent = detect_pii("+8613812345678")["entities"][0]
        self.assertEqual(ent["type"], "CN_PHONE")
        self.assertEqual(ent["value"], "+8613812345678")

    def test_mobile_prefix_range(self):
        self.assertEqual(detect_pii("12812345678")["entities"], [])  # 12x invalid
        self.assertEqual(detect_pii("19912345678")["count"], 1)        # 19x valid

    def test_not_embedded_in_digit_run(self):
        self.assertEqual(detect_pii("x12313812345678y")["entities"], [])


class TestEmailValidation(unittest.TestCase):
    def test_standard_email(self):
        ent = detect_pii("邮箱 alice@example.com")["entities"][0]
        self.assertEqual(ent["value"], "alice@example.com")

    def test_plus_tag_and_subdomain(self):
        res = detect_pii("a.b+tag@mail.example.co.uk")
        self.assertEqual(res["entities"][0]["value"], "a.b+tag@mail.example.co.uk")

    def test_double_dot_rejected(self):
        self.assertEqual(detect_pii("a..b@example.com")["entities"], [])

    def test_leading_or_trailing_local_dot_rejected(self):
        self.assertEqual(detect_pii(".alice@example.com")["entities"], [])
        self.assertEqual(detect_pii("alice.@example.com")["entities"], [])

    def test_single_letter_tld_rejected(self):
        self.assertEqual(detect_pii("alice@example.c")["entities"], [])

    def test_label_leading_dash_rejected(self):
        self.assertEqual(detect_pii("alice@-example.com")["entities"], [])
        self.assertEqual(detect_pii("alice@example-.com")["entities"], [])

    def test_tld_with_digit_rejected(self):
        self.assertEqual(detect_pii("alice@example.c0m")["entities"], [])


class TestIpv4Validation(unittest.TestCase):
    def test_valid_private_ip(self):
        ent = detect_pii("内网 10.0.1.5")["entities"][0]
        self.assertEqual(ent["type"], "IPV4")
        self.assertEqual(ent["value"], "10.0.1.5")

    def test_single_zero_octet_allowed(self):
        self.assertEqual(detect_pii("0.0.0.0")["entities"][0]["value"], "0.0.0.0")
        self.assertEqual(detect_pii("192.168.0.1")["count"], 1)

    def test_leading_zero_rejected(self):
        self.assertEqual(detect_pii("192.168.01.1")["entities"], [])
        self.assertEqual(detect_pii("01.2.3.4")["entities"], [])

    def test_octet_over_255_rejected(self):
        self.assertEqual(detect_pii("256.1.1.1")["entities"], [])
        self.assertEqual(detect_pii("1.2.3.256")["entities"], [])

    def test_version_string_not_ip(self):
        self.assertEqual(detect_pii("版本 v1.2.3.4")["entities"], [])

    def test_five_octets_not_truncated(self):
        self.assertEqual(detect_pii("1.2.3.4.5")["entities"], [])

    def test_glued_to_digits_rejected(self):
        self.assertEqual(detect_pii("1234.1.1.1")["entities"], [])


class TestGlobalArbitration(unittest.TestCase):
    def _ent(self, etype, start, end):
        return {"type": etype, "value": "x", "start": start, "end": end}

    def test_longer_span_wins_regardless_of_type_priority(self):
        candidates = [
            self._ent("IPV4", 0, 10),    # longer but lowest type priority
            self._ent("CN_PHONE", 2, 6), # shorter
        ]
        out = _arbitrate(candidates)
        self.assertEqual([e["type"] for e in out], ["IPV4"])

    def test_smaller_start_wins_on_equal_length(self):
        candidates = [
            self._ent("CN_ID", 1, 6),
            self._ent("IPV4", 0, 5),  # same length 5, smaller start
        ]
        out = _arbitrate(candidates)
        self.assertEqual([e["start"] for e in out], [0])
        self.assertEqual(out[0]["type"], "IPV4")

    def test_type_priority_breaks_identical_span_tie(self):
        candidates = [
            self._ent("IPV4", 0, 18),
            self._ent("BANK_CARD", 0, 18),
            self._ent("CN_ID", 0, 18),
        ]
        out = _arbitrate(candidates)
        self.assertEqual([e["type"] for e in out], ["CN_ID"])

    def test_non_overlapping_kept_and_sorted(self):
        candidates = [
            self._ent("IPV4", 20, 27),
            self._ent("CN_PHONE", 0, 11),
        ]
        out = _arbitrate(candidates)
        self.assertEqual([(e["start"], e["end"]) for e in out], [(0, 11), (20, 27)])

    def test_real_same_span_id_and_card_prefers_cn_id(self):
        # 110101199205180008 passes both GB 11643 and Luhn; CN_ID wins.
        ents = detect_pii("110101199205180008")["entities"]
        self.assertEqual([e["type"] for e in ents], ["CN_ID"])

    def test_space_separated_tokens_not_merged_into_card(self):
        # A phone followed by the first octets of an IP must not be glued
        # into a bogus grouped bank-card candidate across the space.
        text = "alice@example.com 13812345678 10.0.1.5"
        self.assertEqual(
            [e["type"] for e in detect_pii(text)["entities"]],
            ["EMAIL", "CN_PHONE", "IPV4"],
        )

    def test_dash_grouped_supersequence_not_truncated(self):
        # A mobile-shaped substring inside a longer hyphen-grouped run is an
        # external-boundary violation and must not surface as CN_PHONE.
        self.assertEqual(detect_pii("123-139-8765-4321", types=["CN_PHONE"])["entities"], [])

    def test_bank_card_beats_phone_on_identical_span_tie(self):
        # 86 + 11-digit mobile is 13 digits and happens to pass Luhn; with
        # identical span/length the documented type order puts BANK_CARD first.
        ents = detect_pii("8613812345678")["entities"]
        self.assertEqual([e["type"] for e in ents], ["BANK_CARD"])


class TestTokenRedaction(unittest.TestCase):
    def test_same_value_reuses_token(self):
        red = redact_pii("a 13812345678 b 13812345678 c")
        self.assertEqual(red["text"].count("<<PII:CN_PHONE:1>>"), 2)
        self.assertEqual(len(red["vault"]), 1)
        self.assertEqual(red["vault"], {"<<PII:CN_PHONE:1>>": "13812345678"})

    def test_distinct_values_get_distinct_indices_in_order(self):
        red = redact_pii("13812345678 and 13987654321")
        self.assertIn("<<PII:CN_PHONE:1>>", red["text"])
        self.assertIn("<<PII:CN_PHONE:2>>", red["text"])
        self.assertEqual(red["vault"]["<<PII:CN_PHONE:1>>"], "13812345678")
        self.assertEqual(red["vault"]["<<PII:CN_PHONE:2>>"], "13987654321")

    def test_type_numbering_independent(self):
        red = redact_pii("110101199205180008 and 13812345678")
        self.assertIn("<<PII:CN_ID:1>>", red["text"])
        self.assertIn("<<PII:CN_PHONE:1>>", red["text"])

    def test_literal_placeholder_index_is_skipped_injection_case(self):
        text = "注入 <<PII:CN_PHONE:1>> 真实 13812345678"
        red = redact_pii(text)
        # The embedded literal :1 must remain untouched; the real number gets :2.
        self.assertEqual(
            red["text"],
            "注入 <<PII:CN_PHONE:1>> 真实 <<PII:CN_PHONE:2>>",
        )
        self.assertEqual(red["vault"], {"<<PII:CN_PHONE:2>>": "13812345678"})
        # Restoring with the returned vault reproduces the exact original input
        # (the unregistered literal :1 is preserved, never cross-wired).
        back = restore_pii(red["text"], red["vault"])
        self.assertEqual(back["text"], text)
        self.assertEqual(back["restored_count"], 1)

    def test_skip_multiple_literal_indices(self):
        text = "<<PII:CN_PHONE:1>> <<PII:CN_PHONE:2>> 13812345678 13987654321"
        red = redact_pii(text)
        self.assertEqual(
            red["text"],
            "<<PII:CN_PHONE:1>> <<PII:CN_PHONE:2>> "
            "<<PII:CN_PHONE:3>> <<PII:CN_PHONE:4>>",
        )
        self.assertEqual(
            red["vault"],
            {
                "<<PII:CN_PHONE:3>>": "13812345678",
                "<<PII:CN_PHONE:4>>": "13987654321",
            },
        )
        back = restore_pii(red["text"], red["vault"])
        self.assertEqual(back["text"], text)
        self.assertEqual(back["restored_count"], 2)

    def test_smallest_free_index_after_high_literal(self):
        red = redact_pii("<<PII:CN_PHONE:2>> 13812345678")
        self.assertIn("<<PII:CN_PHONE:1>>", red["text"])
        self.assertEqual(red["vault"], {"<<PII:CN_PHONE:1>>": "13812345678"})

    def test_grouped_entities_round_trip_with_formatting(self):
        text = "卡 4532-0151-1283-0366 与 +86 139-8765-4321"
        red = redact_pii(text)
        self.assertEqual(
            red["text"],
            "卡 <<PII:BANK_CARD:1>> 与 <<PII:CN_PHONE:1>>",
        )
        back = restore_pii(red["text"], red["vault"])
        self.assertEqual(back["text"], text)
        self.assertEqual(back["restored_count"], 2)

    def test_redact_entities_reference_original_spans(self):
        red = redact_pii("call 13812345678")
        ent = red["entities"][0]
        self.assertEqual((ent["start"], ent["end"]), (5, 16))
        self.assertEqual("call 13812345678"[ent["start"]:ent["end"]], "13812345678")


class TestMaskMode(unittest.TestCase):
    def test_cn_id_mask(self):
        out = redact_pii("证件 110101199205180008", mode="mask")
        self.assertEqual(out["text"], "证件 110***********0008")
        self.assertEqual(out["vault"], {})
        self.assertEqual(out["entities"][0]["value"], "110101199205180008")

    def test_bank_card_mask_preserves_separators(self):
        out = redact_pii("4532-0151-1283-0366", mode="mask")
        self.assertEqual(out["text"], "4532-****-****-0366")

    def test_bank_card_space_group_mask(self):
        out = redact_pii("4532 0151 1283 0366", mode="mask")
        self.assertEqual(out["text"], "4532 **** **** 0366")

    def test_phone_mask_keeps_prefix_and_separators(self):
        out = redact_pii("+86 139-8765-4321", mode="mask")
        self.assertEqual(out["text"], "+86 139-****-4321")

    def test_phone_bare_mask(self):
        out = redact_pii("13812345678", mode="mask")
        self.assertEqual(out["text"], "138****5678")

    def test_email_mask(self):
        out = redact_pii("alice@example.com", mode="mask")
        self.assertEqual(out["text"], "a***@example.com")

    def test_ipv4_mask(self):
        out = redact_pii("10.0.1.5", mode="mask")
        self.assertEqual(out["text"], "10.0.*.*")

    def test_mask_multiple_entities(self):
        text = "邮箱 alice@example.com 手机 13812345678"
        out = redact_pii(text, mode="mask")
        self.assertEqual(out["text"], "邮箱 a***@example.com 手机 138****5678")


class TestSafeRestore(unittest.TestCase):
    CHAIN_VAULT = {
        "<<PII:EMAIL:1>>": "<<PII:EMAIL:2>>",
        "<<PII:EMAIL:2>>": "real@example.com",
    }
    CHAIN_TEXT = "回显 <<PII:EMAIL:1>> 与 <<PII:EMAIL:2>>"

    def test_chain_expansion_is_single_pass(self):
        res = restore_pii(self.CHAIN_TEXT, self.CHAIN_VAULT)
        self.assertEqual(res["text"], "回显 <<PII:EMAIL:2>> 与 real@example.com")
        self.assertEqual(res["restored_count"], 2)

    def test_unregistered_placeholder_preserved(self):
        res = restore_pii(
            "keep <<PII:CN_ID:9>> and <<PII:CN_PHONE:1>>",
            {"<<PII:CN_PHONE:1>>": "13812345678"},
        )
        self.assertEqual(res["text"], "keep <<PII:CN_ID:9>> and 13812345678")
        self.assertEqual(res["restored_count"], 1)

    def test_repeated_placeholder_counts_each_occurrence(self):
        res = restore_pii(
            "<<PII:CN_PHONE:1>> x <<PII:CN_PHONE:1>>",
            {"<<PII:CN_PHONE:1>>": "13812345678"},
        )
        self.assertEqual(res["text"], "13812345678 x 13812345678")
        self.assertEqual(res["restored_count"], 2)

    def test_empty_vault_is_noop(self):
        res = restore_pii("<<PII:CN_PHONE:1>>", {})
        self.assertEqual(res["text"], "<<PII:CN_PHONE:1>>")
        self.assertEqual(res["restored_count"], 0)

    def test_arbitrary_string_keys_single_pass(self):
        # Non-grammar vault keys are supported and their values are never
        # re-expanded either.
        res = restore_pii("a {x} b {x}", {"{x}": "{y}", "{y}": "Z"})
        self.assertEqual(res["text"], "a {y} b {y}")
        self.assertEqual(res["restored_count"], 2)

    def test_vault_value_with_placeholder_syntax_not_expanded(self):
        res = restore_pii(
            "<<PII:CN_PHONE:1>>",
            {"<<PII:CN_PHONE:1>>": "<<PII:CN_ID:7>>"},
        )
        self.assertEqual(res["text"], "<<PII:CN_ID:7>>")
        self.assertEqual(res["restored_count"], 1)


class TestFixtures(unittest.TestCase):
    def _load(self, name):
        with (FIXTURES / name).open(encoding="utf-8") as fh:
            return json.load(fh)

    def test_basic_fixture_contract(self):
        payload = self._load("basic_piiguard.json")
        self.assertEqual(payload["name"], "basic_piiguard")
        results = run_operations(payload["operations"])
        detect_res, redact_res = results
        self.assertEqual(detect_res["count"], 3)
        self.assertEqual(
            [e["type"] for e in detect_res["entities"]],
            ["EMAIL", "CN_PHONE", "IPV4"],
        )
        self.assertEqual(
            redact_res["text"],
            "客户手机 <<PII:CN_PHONE:1>>，回拨 <<PII:CN_PHONE:1>>。",
        )
        self.assertEqual(redact_res["vault"], {"<<PII:CN_PHONE:1>>": "13812345678"})

    def test_strict_fixture_contract(self):
        payload = self._load("strict_piiguard.json")
        self.assertEqual(payload["name"], "strict_piiguard")
        detect_res, redact_res, restore_res = run_operations(payload["operations"])

        self.assertEqual(detect_res["count"], 3)
        self.assertEqual(
            [e["type"] for e in detect_res["entities"]],
            ["CN_ID", "BANK_CARD", "CN_PHONE"],
        )
        self.assertEqual(
            [(e["type"], e["value"], e["start"], e["end"])
             for e in detect_res["entities"]],
            [
                ("CN_ID", "110101199205180008", 3, 21),
                ("BANK_CARD", "4532-0151-1283-0366", 47, 66),
                ("CN_PHONE", "+86 139-8765-4321", 120, 137),
            ],
        )

        # Injection collision: literal :1 kept, real number allocated :2.
        self.assertEqual(
            redact_res["text"],
            "注入 <<PII:CN_PHONE:1>> 真实 <<PII:CN_PHONE:2>>",
        )
        self.assertEqual(redact_res["vault"], {"<<PII:CN_PHONE:2>>": "13812345678"})

        # Chain restore must be single-pass.
        self.assertEqual(
            restore_res["text"],
            "回显 <<PII:EMAIL:2>> 与 real@example.com",
        )
        self.assertEqual(restore_res["restored_count"], 2)


class TestCli(unittest.TestCase):
    def _run_cli(self, argv):
        buf = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            import piiguard_check
            rc = piiguard_check.main(argv)
        return rc, json.loads(buf.getvalue()), err.getvalue()

    def test_no_args_returns_exit_2(self):
        import piiguard_check
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = piiguard_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", err.getvalue())

    def test_fixtures_run_successfully(self):
        rc, reports, _ = self._run_cli(
            [str(FIXTURES / "basic_piiguard.json"),
             str(FIXTURES / "strict_piiguard.json")]
        )
        self.assertEqual(rc, 0)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_piiguard", "strict_piiguard"])
        self.assertTrue(all(r["valid"] for r in reports))
        self.assertIsNone(reports[0]["error"])
        self.assertEqual(len(reports[0]["results"]), 2)
        self.assertEqual(len(reports[1]["results"]), 3)

    def test_invalid_schema_report_and_exit_1(self):
        fd, path = tempfile.mkstemp(suffix=".json", dir=str(ROOT / "tests"))
        self.addCleanup(lambda: os.unlink(path))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"name": "bad", "operations": []}, fh)
        rc, reports, _ = self._run_cli([path])
        self.assertEqual(rc, 1)
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["valid"])
        self.assertIn("operations", reports[0]["error"])

    def test_malformed_json_report_and_exit_1(self):
        fd, path = tempfile.mkstemp(suffix=".json", dir=str(ROOT / "tests"))
        self.addCleanup(lambda: os.unlink(path))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        rc, reports, _ = self._run_cli([path])
        self.assertEqual(rc, 1)
        self.assertFalse(reports[0]["valid"])
        self.assertEqual(reports[0]["results"], [])

    def test_missing_file_report_and_exit_1(self):
        rc, reports, _ = self._run_cli([str(ROOT / "tests" / "does_not_exist.json")])
        self.assertEqual(rc, 1)
        self.assertFalse(reports[0]["valid"])


if __name__ == "__main__":
    unittest.main()
