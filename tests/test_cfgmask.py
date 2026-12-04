import unittest

from cfgmask import audit_grammar, compute_token_mask


class TestCfgMaskBasic(unittest.TestCase):
    def test_basic_audit_clean(self):
        rules = {"S": [[{"lit": "ok"}]]}
        res = audit_grammar("S", rules)
        self.assertTrue(res["ok"])
        self.assertEqual(res["issue_count"], 0)

    def test_basic_mask_digit(self):
        rules = {"S": [[{"lit": "id="}, {"charset": "0-9"}]]}
        vocab = [{"id": 0, "text": "<EOS>", "is_eos": True}, {"id": 1, "text": "7"}, {"id": 2, "text": "a"}]
        res = compute_token_mask("S", rules, "id=", vocab)
        self.assertTrue(res["prefix_valid"])
        self.assertFalse(res["prefix_complete"])
        self.assertEqual(res["allowed_ids"], [1])


if __name__ == "__main__":
    unittest.main()
