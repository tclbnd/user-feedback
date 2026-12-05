import unittest

from piiguard import detect_pii, redact_pii, restore_pii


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


if __name__ == "__main__":
    unittest.main()
