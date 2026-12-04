import unittest

from piiguard import detect_pii, redact_pii, restore_pii, run_operations
from piiguard.guard import _arbitrate


class TestPiiGuardBasic(unittest.TestCase):
    def test_basic_detect_email_and_phone(self):
        res = detect_pii("contact alice@example.com or 13812345678")
        self.assertEqual(res["count"], 2)
        self.assertEqual([e["type"] for e in res["entities"]], ["EMAIL", "CN_PHONE"])

    def test_basic_redact_and_restore(self):
        red = redact_pii("call 13812345678")
        self.assertIn("<<PII:CN_PHONE:1>>", red["text"])
        back = restore_pii(red["text"], red["vault"])
        self.assertEqual(back["text"], "call 13812345678")
        self.assertEqual(back["restored_count"], 1)


class TestCnIdValidation(unittest.TestCase):
    def test_valid_id_is_detected(self):
        res = detect_pii("证件 110101199205180008")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["type"], "CN_ID")

    def test_lowercase_x_is_valid(self):
        self.assertEqual(detect_pii("11010519491231002x")["count"], 1)

    def test_invalid_leap_day_1900_rejected(self):
        self.assertEqual(detect_pii("110101190002290011")["count"], 0)

    def test_valid_leap_day_2000_accepted(self):
        self.assertEqual(detect_pii("110101200002290018")["count"], 1)

    def test_invalid_leap_day_2001_rejected(self):
        self.assertEqual(detect_pii("110101200102290015")["count"], 0)

    def test_invalid_province_rejected(self):
        self.assertEqual(detect_pii("990101199001010019")["count"], 0)

    def test_bad_checksum_rejected(self):
        self.assertEqual(detect_pii("110101199205180007")["count"], 0)

    def test_not_cut_from_longer_digit_run(self):
        self.assertEqual(detect_pii("20240101123456789012")["count"], 0)
        self.assertEqual(detect_pii("x110101199205180008")["count"], 0)

    def test_id_beats_bank_card_on_same_span(self):
        res = detect_pii("110101199205180008")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["type"], "CN_ID")


class TestBankCardValidation(unittest.TestCase):
    def test_hyphen_grouped_card_detected(self):
        res = detect_pii("卡号 4532-0151-1283-0366")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["type"], "BANK_CARD")
        self.assertEqual(res["entities"][0]["value"], "4532-0151-1283-0366")

    def test_space_grouped_card_detected(self):
        res = detect_pii("4000 0000 0000 0002")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["type"], "BANK_CARD")

    def test_bad_luhn_rejected(self):
        self.assertEqual(detect_pii("4532-0151-1283-0367")["count"], 0)

    def test_wrong_lengths_rejected(self):
        self.assertEqual(detect_pii("45320151128303661234")["count"], 0)

    def test_repeated_separators_rejected(self):
        self.assertEqual(detect_pii("4532--0151--1283--0366")["count"], 0)


class TestPhoneValidation(unittest.TestCase):
    def test_plain_phone(self):
        res = detect_pii("手机 13812345678")
        self.assertEqual(res["entities"][0]["value"], "13812345678")

    def test_plus_86_with_separators(self):
        res = detect_pii("手机 +86 139-8765-4321")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["type"], "CN_PHONE")
        self.assertEqual(res["entities"][0]["value"], "+86 139-8765-4321")

    def test_86_prefix_without_space(self):
        res = detect_pii("8613987654321")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["type"], "CN_PHONE")

    def test_invalid_prefix_rejected(self):
        self.assertEqual(detect_pii("12812345678")["count"], 0)

    def test_not_cut_from_longer_digit_run(self):
        self.assertEqual(detect_pii("138123456780")["count"], 0)


class TestEmailValidation(unittest.TestCase):
    def test_standard_email(self):
        self.assertEqual(detect_pii("alice@example.com")["count"], 1)

    def test_double_dot_local_rejected(self):
        self.assertEqual(detect_pii("a..b@example.com")["count"], 0)

    def test_leading_dot_local_rejected(self):
        self.assertEqual(detect_pii(".abc@example.com")["count"], 0)

    def test_domain_needs_two_labels(self):
        self.assertEqual(detect_pii("a@localhost")["count"], 0)

    def test_tld_needs_two_letters(self):
        self.assertEqual(detect_pii("a@b.c")["count"], 0)
        self.assertEqual(detect_pii("a@b.12")["count"], 0)

    def test_hyphen_edges_in_label_rejected(self):
        self.assertEqual(detect_pii("a@-bad.com")["count"], 0)
        self.assertEqual(detect_pii("a@bad-.com")["count"], 0)

    def test_trailing_punctuation_not_included(self):
        res = detect_pii("(alice@example.com).")
        self.assertEqual(res["entities"][0]["value"], "alice@example.com")

    def test_host_with_extra_label_not_truncated(self):
        self.assertEqual(detect_pii("a@example.com.x")["count"], 0)

    def test_longer_email_beats_inner_phone(self):
        res = detect_pii("13987654321@example.com")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["entities"][0]["type"], "EMAIL")


class TestIpv4Validation(unittest.TestCase):
    def test_standard_ipv4(self):
        res = detect_pii("内网 10.0.1.5")
        self.assertEqual(res["entities"][0]["value"], "10.0.1.5")

    def test_leading_zero_rejected(self):
        self.assertEqual(detect_pii("192.168.01.1")["count"], 0)

    def test_octet_over_255_rejected(self):
        self.assertEqual(detect_pii("256.1.1.1")["count"], 0)

    def test_version_string_not_matched(self):
        self.assertEqual(detect_pii("v1.2.3.4")["count"], 0)
        self.assertEqual(detect_pii("1.2.3.4.5")["count"], 0)

    def test_single_zero_octet_allowed(self):
        self.assertEqual(detect_pii("10.0.0.1")["count"], 1)


class TestArbitration(unittest.TestCase):
    def test_longest_span_wins(self):
        res = detect_pii("13987654321@example.com")
        self.assertEqual([e["type"] for e in res["entities"]], ["EMAIL"])

    def test_type_priority_breaks_same_span_tie(self):
        selected = _arbitrate(
            [
                {"type": "BANK_CARD", "value": "x", "start": 0, "end": 18},
                {"type": "CN_ID", "value": "y", "start": 0, "end": 18},
            ]
        )
        self.assertEqual(selected[0]["type"], "CN_ID")

    def test_earlier_start_wins_equal_length(self):
        selected = _arbitrate(
            [
                {"type": "IPV4", "value": "a", "start": 3, "end": 8},
                {"type": "CN_ID", "value": "b", "start": 0, "end": 5},
            ]
        )
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["start"], 0)

    def test_entities_sorted_by_start(self):
        res = detect_pii("alice@example.com 和 10.0.1.5")
        starts = [e["start"] for e in res["entities"]]
        self.assertEqual(starts, sorted(starts))


class TestTokenRedaction(unittest.TestCase):
    def test_same_value_reuses_token(self):
        red = redact_pii("客户手机 13812345678，回拨 13812345678。")
        self.assertEqual(red["text"].count("<<PII:CN_PHONE:1>>"), 2)
        self.assertEqual(len(red["vault"]), 1)

    def test_skips_literal_placeholder_index(self):
        red = redact_pii("注入 <<PII:CN_PHONE:1>> 真实 13812345678")
        self.assertNotIn("<<PII:CN_PHONE:1>>", red["vault"])
        self.assertEqual(red["vault"], {"<<PII:CN_PHONE:2>>": "13812345678"})

    def test_skips_multiple_literal_indices(self):
        red = redact_pii("<<PII:CN_PHONE:1>> <<PII:CN_PHONE:2>> x 13812345678")
        self.assertEqual(red["vault"], {"<<PII:CN_PHONE:3>>": "13812345678"})

    def test_fills_gap_before_reserved_index(self):
        red = redact_pii("<<PII:CN_PHONE:1>> <<PII:CN_PHONE:3>> x 13812345678")
        self.assertEqual(red["vault"], {"<<PII:CN_PHONE:2>>": "13812345678"})


class TestMaskMode(unittest.TestCase):
    def test_mask_cn_id(self):
        red = redact_pii("110101199205180008", mode="mask")
        self.assertEqual(red["text"], "110" + "*" * 11 + "0008")
        self.assertEqual(red["vault"], {})

    def test_mask_bank_card_keeps_separators(self):
        red = redact_pii("4532-0151-1283-0366", mode="mask")
        self.assertEqual(red["text"], "4532-****-****-0366")
        self.assertEqual(red["vault"], {})

    def test_mask_phone_keeps_prefix(self):
        red = redact_pii("+86 139-8765-4321", mode="mask")
        self.assertEqual(red["text"], "+86 139-****-4321")

    def test_mask_email(self):
        red = redact_pii("alice@example.com", mode="mask")
        self.assertEqual(red["text"], "a***@example.com")

    def test_mask_ipv4(self):
        red = redact_pii("10.0.1.5", mode="mask")
        self.assertEqual(red["text"], "10.0.*.*")


class TestRestore(unittest.TestCase):
    def test_single_pass_prevents_chain_expansion(self):
        vault = {
            "<<PII:EMAIL:1>>": "<<PII:EMAIL:2>>",
            "<<PII:EMAIL:2>>": "real@example.com",
        }
        res = restore_pii("回显 <<PII:EMAIL:1>> 与 <<PII:EMAIL:2>>", vault)
        self.assertEqual(res["text"], "回显 <<PII:EMAIL:2>> 与 real@example.com")
        self.assertEqual(res["restored_count"], 2)

    def test_unknown_placeholder_left_intact(self):
        vault = {"<<PII:CN_PHONE:1>>": "13812345678"}
        res = restore_pii("<<PII:CN_PHONE:1>> <<PII:CN_PHONE:9>>", vault)
        self.assertEqual(res["text"], "13812345678 <<PII:CN_PHONE:9>>")
        self.assertEqual(res["restored_count"], 1)

    def test_counts_occurrences(self):
        vault = {"<<PII:CN_PHONE:1>>": "13812345678"}
        res = restore_pii("<<PII:CN_PHONE:1>> / <<PII:CN_PHONE:1>>", vault)
        self.assertEqual(res["restored_count"], 2)


class TestRunOperations(unittest.TestCase):
    def test_types_filter(self):
        res = run_operations([{"op": "detect", "text": "a@b.com 10.0.0.1", "types": ["IPV4"]}])
        self.assertEqual(res[0]["count"], 1)
        self.assertEqual(res[0]["entities"][0]["type"], "IPV4")


if __name__ == "__main__":
    unittest.main()

