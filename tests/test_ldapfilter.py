import unittest
from ldapfilter import decode_ber, encode_ber, evaluate_filter, format_filter, parse_filter


class BasicLdapFilterTests(unittest.TestCase):
    def test_basic_equality_match(self):
        node = parse_filter("(cn=Alice Lin)")
        entry = {"dn": "cn=Alice Lin,dc=corp", "attrs": {"cn": ["Alice Lin"]}}
        self.assertEqual(evaluate_filter(node, entry), "TRUE")
        self.assertEqual(format_filter(decode_ber(encode_ber(node))), "(cn=Alice Lin)")

    def test_case_insensitive_equality_mismatch(self):
        node = parse_filter("(cn=ALICE LIN)")
        e1 = {"dn": "cn=Alice Lin,dc=corp", "attrs": {"cn": ["alice lin"]}}
        e2 = {"dn": "cn=Bob Wu,dc=corp", "attrs": {"cn": ["Bob Wu"]}}
        self.assertEqual(evaluate_filter(node, e1), "TRUE")
        self.assertEqual(evaluate_filter(node, e2), "FALSE")


if __name__ == "__main__":
    unittest.main()
