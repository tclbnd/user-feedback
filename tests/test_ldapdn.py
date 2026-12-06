import json
import unittest
from pathlib import Path

from ldapdn import (
    LdapDnError,
    canonicalize_dn,
    dn_equals,
    evaluate_case,
    is_ancestor,
    parse_dn,
)


class BasicLdapDnTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_dn.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertTrue(rep["results"][1]["equal"])
        self.assertTrue(rep["results"][2]["is_ancestor"])

    def test_strict_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/strict_rfc4514.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        parse, canon, equals, anc_root, anc_prefix = rep["results"]
        self.assertEqual(parse["canonical"], "cn=\\ Alice\\, Jr.\\ +ou=研发,dc=Example,dc=COM")
        self.assertEqual(canon["canonical"], "cn=\\#hash\\+plus\\=eq\\ ,ou=#04024869,dc=Corp")
        self.assertTrue(equals["equal"])
        self.assertTrue(anc_root["is_ancestor"])
        self.assertFalse(anc_prefix["is_ancestor"])


class ParseDnTest(unittest.TestCase):
    def test_root_dse(self):
        self.assertEqual(parse_dn(""), [])
        self.assertEqual(canonicalize_dn(""), "")

    def test_escaped_comma_and_space(self):
        rdns = parse_dn(r"cn=\ Alice\,\ Jr.\ ,dc=example")
        self.assertEqual(len(rdns), 2)
        ava = rdns[0][0]
        self.assertEqual(ava["value"], " Alice, Jr. ")
        self.assertFalse(ava["is_hex"])

    def test_utf8_hex_escape_decoding(self):
        rdns = parse_dn(r"2.5.4.11=\E7\A0\94\E5\8F\91")
        ava = rdns[0][0]
        self.assertEqual(ava["type"], "ou")
        self.assertEqual(ava["raw_type"], "2.5.4.11")
        self.assertEqual(ava["value"], "研发")

    def test_hex_escape_mixed_with_literal(self):
        rdns = parse_dn(r"cn=a\20b")
        self.assertEqual(rdns[0][0]["value"], "a b")

    def test_hex_ber_value(self):
        rdns = parse_dn("ou=#04024869")
        ava = rdns[0][0]
        self.assertTrue(ava["is_hex"])
        self.assertEqual(ava["value"], "#04024869")

    def test_hex_ber_value_lowercased(self):
        rdns = parse_dn("ou=#040248AB")
        self.assertEqual(rdns[0][0]["value"], "#040248ab")

    def test_multi_valued_rdn_sorted(self):
        rdns = parse_dn("OU=Ops+cn=Alice")
        self.assertEqual([a["type"] for a in rdns[0]], ["cn", "ou"])

    def test_oid_short_name_mapping(self):
        rdns = parse_dn("2.5.4.3=x,0.9.2342.19200300.100.1.25=y,1.2.3.4=z")
        self.assertEqual(rdns[0][0]["type"], "cn")
        self.assertEqual(rdns[1][0]["type"], "dc")
        self.assertEqual(rdns[2][0]["type"], "1.2.3.4")

    def test_descr_lowercased(self):
        rdns = parse_dn("Ou=Eng")
        self.assertEqual(rdns[0][0]["type"], "ou")
        self.assertEqual(rdns[0][0]["raw_type"], "Ou")

    def test_reject_invalid_input(self):
        bad = [
            "cn",                # missing '='
            "cn=a,b",            # missing '=' in second RDN
            "cn=a,",             # dangling comma
            "cn=a+",             # dangling plus
            "cn=a\\",            # trailing backslash
            "cn=\\q",            # invalid escape
            "cn=\\2",            # incomplete hex escape
            "cn=\\zz",           # invalid hex escape
            "cn=\\c3\\28",       # invalid UTF-8 byte sequence
            "cn=#0",             # odd-length BER hexstring
            "cn=#",              # empty BER hexstring
            "cn=a;dc=com",       # obsolete ';' separator
            "cn=a+cn=b",         # duplicate attribute type in one RDN
            "CN=a+2.5.4.3=b",    # duplicate after OID/short-name normalization
            "1.02.3=x",          # invalid numericoid (leading zero)
            "cn =a",             # space not allowed in attribute type
            123,                 # non-string input
        ]
        for dn in bad:
            with self.assertRaises(LdapDnError, msg=repr(dn)):
                parse_dn(dn)


class CanonicalizeDnTest(unittest.TestCase):
    def test_minimal_escaping(self):
        self.assertEqual(canonicalize_dn("cn=a\\+b\\=c\\<d\\>\\;e\\\\"), "cn=a\\+b\\=c\\<d\\>\\;e\\\\")

    def test_leading_hash_and_edge_spaces(self):
        self.assertEqual(canonicalize_dn(r"cn=\#hash"), r"cn=\#hash")
        self.assertEqual(canonicalize_dn(r"cn=\ lead"), r"cn=\ lead")
        self.assertEqual(canonicalize_dn(r"cn=trail\ "), r"cn=trail\ ")
        # inner spaces and '#' are not escaped
        self.assertEqual(canonicalize_dn(r"cn=a  b#c"), "cn=a  b#c")

    def test_control_chars_hex_escaped_lowercase(self):
        self.assertEqual(canonicalize_dn("cn=a\x00b\x1fc\x7fd"), r"cn=a\00b\1fc\7fd")

    def test_hex_value_passthrough(self):
        self.assertEqual(canonicalize_dn("ou=#04024869"), "ou=#04024869")

    def test_roundtrip(self):
        canon = canonicalize_dn(r"cn=\ Alice\,\ Jr.\ +ou=研发,dc=Example,dc=COM")
        self.assertEqual(canonicalize_dn(canon), canon)


class DnEqualsTest(unittest.TestCase):
    def test_case_and_whitespace_insensitive(self):
        self.assertTrue(dn_equals("cn=Alice   Smith", r"cn=\  alice smith\ "))

    def test_oid_short_name_equivalence(self):
        self.assertTrue(dn_equals("2.5.4.11=Ops,dc=example", "ou=ops,DC=example"))

    def test_multi_valued_rdn_order_irrelevant(self):
        self.assertTrue(dn_equals("cn=a+ou=b,dc=x", "OU=B+CN=A,dc=x"))

    def test_hex_only_matches_hex(self):
        self.assertTrue(dn_equals("ou=#04024869", "ou=#04024869"))
        self.assertFalse(dn_equals("ou=#04024869", "ou=Hi"))
        self.assertFalse(dn_equals("ou=#04024869", "ou=#0402486A"))

    def test_unequal(self):
        self.assertFalse(dn_equals("cn=a,dc=x", "cn=a,dc=y"))
        self.assertFalse(dn_equals("cn=a", "cn=a,dc=x"))
        self.assertFalse(dn_equals("cn=a+ou=b", "cn=a"))


class IsAncestorTest(unittest.TestCase):
    def test_root_dse_ancestor_of_everything(self):
        self.assertTrue(is_ancestor("", "dc=com"))
        self.assertTrue(is_ancestor("", "dc=com", strict=True))
        self.assertTrue(is_ancestor("", ""))
        self.assertFalse(is_ancestor("", "", strict=True))

    def test_self(self):
        self.assertTrue(is_ancestor("dc=com", "dc=com"))
        self.assertFalse(is_ancestor("dc=com", "dc=com", strict=True))

    def test_rdn_boundary_not_string_prefix(self):
        self.assertFalse(is_ancestor("ou=eng,dc=com", "ou=myeng,dc=com"))
        self.assertTrue(is_ancestor("ou=eng,dc=com", "cn=a,ou=eng,dc=com"))

    def test_semantic_comparison(self):
        self.assertTrue(is_ancestor("2.5.4.11=ENG,dc=com", "cn=a,ou=eng,DC=com", strict=True))

    def test_longer_ancestor(self):
        self.assertFalse(is_ancestor("cn=a,dc=com", "dc=com"))

    def test_reject_non_bool_strict(self):
        with self.assertRaises(LdapDnError):
            is_ancestor("dc=com", "dc=com", strict=1)


class EvaluateCaseTest(unittest.TestCase):
    def test_schema_validation(self):
        bad = [
            {},
            {"name": "", "operations": [{"op": "parse", "dn": "cn=a"}]},
            {"name": "  ", "operations": [{"op": "parse", "dn": "cn=a"}]},
            {"name": "x"},
            {"name": "x", "operations": []},
            {"name": "x", "operations": [{"op": "parse"}]},
            {"name": "x", "operations": [{"op": "parse", "dn": 1}]},
            {"name": "x", "operations": [{"op": "equals", "left": "cn=a"}]},
            {"name": "x", "operations": [{"op": "is_ancestor", "ancestor": "", "target": "", "strict": "yes"}]},
            {"name": "x", "operations": [{"op": "nope", "dn": "cn=a"}]},
            {"name": "x", "operations": ["parse"]},
        ]
        for payload in bad:
            with self.assertRaises(LdapDnError, msg=repr(payload)):
                evaluate_case(payload)

    def test_strict_defaults_false(self):
        rep = evaluate_case({
            "name": "t",
            "operations": [{"op": "is_ancestor", "ancestor": "dc=com", "target": "dc=com"}],
        })
        self.assertTrue(rep["results"][0]["is_ancestor"])

    def test_invalid_dn_marks_case_invalid(self):
        with self.assertRaises(LdapDnError):
            evaluate_case({"name": "t", "operations": [{"op": "parse", "dn": "cn=a,"}]})


if __name__ == "__main__":
    unittest.main()
