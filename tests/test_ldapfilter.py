import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ldap_eval  # noqa: E402
from ldapfilter import (  # noqa: E402
    LdapFilterError,
    decode_ber,
    encode_ber,
    evaluate_case,
    evaluate_filter,
    format_filter,
    parse_filter,
)
from ldapfilter.codec import escape_assertion_bytes  # noqa: E402

FIXTURES = ROOT / "fixtures"
AUDIT_HEX = (
    "a05fa131a9198108322e352e31332e3582026f7583065365634f7073840101"
    "a214a312040a6c6567616379466c6167040474727565"
    "a4180402636e301280074c75c48d69c48782072861646d696e29"
    "a50a04056c6576656c04013387046d61696c"
)
AUDIT_ROUNDTRIP = (
    "(&(|(ou:dn:2.5.13.5:=SecOps)(!(legacyFlag=true)))"
    "(cn=Lučić*\\28admin\\29)(level>=3)(mail=*))"
)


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

    def test_readme_equality_ber_vector(self):
        # Canonical definite-length vector for "(cn=Alice L)" (value is
        # seven bytes: A-l-i-c-e-space-L).
        vector = "a30d0402636e0407416c696365204c"
        node = parse_filter("(cn=Alice L)")
        self.assertEqual(encode_ber(node).hex(), vector)
        self.assertEqual(
            format_filter(decode_ber(bytes.fromhex(vector))), "(cn=Alice L)"
        )


class ParserTests(unittest.TestCase):
    def test_nested_boolean_combinations(self):
        node = parse_filter(
            "(&(uid=alice)(|(cn=A)(cn=B))(!(disabled=true)))"
        )
        self.assertEqual(node["op"], "and")
        self.assertEqual([c["op"] for c in node["children"]],
                         ["eq", "or", "not"])
        or_node = node["children"][1]
        self.assertEqual([c["attr"] for c in or_node["children"]], ["cn", "cn"])
        not_node = node["children"][2]
        self.assertEqual(not_node["child"]["op"], "eq")
        self.assertEqual(not_node["child"]["attr"], "disabled")
        self.assertEqual(not_node["child"]["value"], b"true")

    def test_boolean_canonical_roundtrip(self):
        text = "(&(uid=alice)(|(cn=A)(cn=B))(!(disabled=true)))"
        node = parse_filter(text)
        self.assertEqual(format_filter(node), text)
        self.assertEqual(
            format_filter(decode_ber(encode_ber(node))), text
        )

    def test_presence_assertion(self):
        node = parse_filter("(mail=*)")
        self.assertEqual(node, {"op": "present", "attr": "mail"})
        self.assertEqual(format_filter(node), "(mail=*)")
        self.assertEqual(encode_ber(node).hex(), "87046d61696c")

    def test_substring_multi_segments_and_hex_escapes(self):
        text = "(cn=Lu\\c4\\8di\\c4\\87*\\28admin\\29)"
        node = parse_filter(text)
        self.assertEqual(node["op"], "substr")
        self.assertEqual(node["attr"], "cn")
        self.assertEqual(node["initial"], "Lučić".encode("utf-8"))
        self.assertEqual(node["any"], [])
        self.assertEqual(node["final"], b"(admin)")
        # Canonical rendering keeps valid UTF-8 raw and hex-escapes ().
        self.assertEqual(
            format_filter(node),
            "(cn=Lučić*\\28admin\\29)",
        )
        self.assertEqual(
            format_filter(decode_ber(encode_ber(node))),
            "(cn=Lučić*\\28admin\\29)",
        )

    def test_substring_wildcard_positions(self):
        cases = {
            "(cn=*admin*)": (None, [b"admin"], None, "(cn=*admin*)"),
            "(cn=a*b*c)": (b"a", [b"b"], b"c", "(cn=a*b*c)"),
            "(cn=foo*)": (b"foo", [], None, "(cn=foo*)"),
            "(cn=*foo)": (None, [], b"foo", "(cn=*foo)"),
            "(cn=*a*b)": (None, [b"a"], b"b", "(cn=*a*b)"),
            "(cn=a*b*)": (b"a", [b"b"], None, "(cn=a*b*)"),
        }
        for text, (initial, any_values, final, canonical) in cases.items():
            with self.subTest(text=text):
                node = parse_filter(text)
                self.assertEqual(node["op"], "substr")
                self.assertEqual(node["initial"], initial)
                self.assertEqual(node["any"], any_values)
                self.assertEqual(node["final"], final)
                self.assertEqual(format_filter(node), canonical)
                self.assertEqual(
                    format_filter(decode_ber(encode_ber(node))), canonical
                )

    def test_escape_forms(self):
        self.assertEqual(parse_filter("(cn=a\\28b\\29c)")["value"], b"a(b)c")
        self.assertEqual(parse_filter("(cn=a\\41b)")["value"], b"aAb")
        # Escaped star is a literal value byte, not a substring separator.
        node = parse_filter("(cn=a\\*b)")
        self.assertEqual(node["op"], "eq")
        self.assertEqual(node["value"], b"a*b")
        self.assertEqual(format_filter(node), "(cn=a\\2ab)")
        # Escaped backslash decodes to a single 0x5c byte.
        node = parse_filter("(cn=a\\\\b)")
        self.assertEqual(node["value"], b"a\\b")
        self.assertEqual(format_filter(node), "(cn=a\\5cb)")

    def test_canonical_escape_bytes_helper(self):
        self.assertEqual(escape_assertion_bytes(b"a b"), "a b")
        self.assertEqual(escape_assertion_bytes(b"a(b)"), "a\\28b\\29")
        self.assertEqual(escape_assertion_bytes(b"x*y\\z"), "x\\2ay\\5cz")
        self.assertEqual(escape_assertion_bytes(b"\x01\x7f"), "\\01\\7f")
        self.assertEqual(escape_assertion_bytes(b"Lu\xc4\x8d"), "Luč")
        # Invalid UTF-8 octets are escaped individually.
        self.assertEqual(escape_assertion_bytes(b"\xff\xfe"), "\\ff\\fe")

    def test_extensible_match_header(self):
        node = parse_filter("(ou:dn:2.5.13.5:=SecOps)")
        self.assertEqual(node, {
            "op": "ext", "attr": "ou", "dn": True,
            "rule": "2.5.13.5", "value": b"SecOps",
        })
        self.assertEqual(
            format_filter(node), "(ou:dn:2.5.13.5:=SecOps)"
        )
        self.assertEqual(
            format_filter(decode_ber(encode_ber(node))),
            "(ou:dn:2.5.13.5:=SecOps)",
        )

    def test_extensible_rule_name_and_omitted_parts(self):
        node = parse_filter("(cn:caseIgnoreMatch:=Alice)")
        self.assertEqual(node["op"], "ext")
        self.assertEqual(node["attr"], "cn")
        self.assertEqual(node["rule"], "caseIgnoreMatch")
        self.assertFalse(node["dn"])

        node = parse_filter("(:dn:=secret)")
        self.assertEqual(node["attr"], None)
        self.assertEqual(node["dn"], True)
        self.assertEqual(node["rule"], None)
        self.assertEqual(node["value"], b"secret")
        self.assertEqual(format_filter(node), "(:dn:=secret)")

        node = parse_filter("(cn:=Alice)")
        self.assertEqual(node["rule"], None)
        self.assertFalse(node["dn"])
        self.assertEqual(format_filter(node), "(cn:=Alice)")

    def test_ordering_and_approx_operators_parse(self):
        self.assertEqual(parse_filter("(level>=3)")["op"], "ge")
        self.assertEqual(parse_filter("(level<=3)")["op"], "le")
        self.assertEqual(parse_filter("(cn~=alice)")["op"], "approx")
        self.assertEqual(parse_filter("(level>=3)")["value"], b"3")

    def test_attribute_options_preserved_and_base_matched(self):
        node = parse_filter("(cn;lang-en=Alice)")
        self.assertEqual(node["attr"], "cn;lang-en")
        entry = {"dn": "cn=Alice,dc=corp", "attrs": {"cn;lang-en": ["Alice"]}}
        self.assertEqual(evaluate_filter(node, entry), "TRUE")

    def test_malformed_filters_raise(self):
        bad = [
            "",
            "nonsense",
            "(cn=Alice",          # missing close
            "(cn=Alice))",        # trailing data
            "(&)",                # empty and
            "(|)",                # empty or
            "(!)",                # missing filter
            "(ou:dn=true)",       # modifiers without :=
            "(cn=a\\zz)",         # bad escape
            "()",                 # empty comp
            123,                  # non-string
        ]
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(LdapFilterError):
                    parse_filter(text)

    def test_empty_assertion_accepted_leniently(self):
        node = parse_filter("(cn=)")
        self.assertEqual(node, {"op": "eq", "attr": "cn", "value": b""})


class BerCodecTests(unittest.TestCase):
    def test_extensible_ber_vector(self):
        # Hand-computed RFC 4511 MatchingRuleAssertion (context [9] replaces
        # the outer SEQUENCE tag; fields in fixed order; dnAttributes TRUE).
        node = parse_filter("(ou:dn:2.5.13.5:=SecOps)")
        self.assertEqual(
            encode_ber(node).hex(),
            "a9198108322e352e31332e3582026f7583065365634f7073840101",
        )
        decoded = decode_ber(bytes.fromhex(
            "a9198108322e352e31332e3582026f7583065365634f7073840101"
        ))
        self.assertEqual(decoded["rule"], "2.5.13.5")
        self.assertEqual(decoded["attr"], "ou")
        self.assertEqual(decoded["value"], b"SecOps")
        self.assertTrue(decoded["dn"])

    def test_substring_ber_vector(self):
        node = parse_filter("(cn=foo*bar)")
        self.assertEqual(
            encode_ber(node).hex(),
            "a4100402636e300a8003666f6f8203626172",
        )
        decoded = decode_ber(bytes.fromhex(
            "a4100402636e300a8003666f6f8203626172"
        ))
        self.assertEqual(decoded["initial"], b"foo")
        self.assertEqual(decoded["final"], b"bar")

    def test_boolean_ber_tags_and_nesting(self):
        node = parse_filter("(&(cn=a)(|(cn=b)(cn=c)))")
        ber = encode_ber(node)
        self.assertEqual(ber[0], 0xA0)  # and [0] constructed
        decoded = decode_ber(ber)
        self.assertEqual(node["op"], "and")
        self.assertEqual(decoded["children"][0]["op"], "eq")
        self.assertEqual(decoded["children"][1]["op"], "or")

    def test_not_ber_tag(self):
        ber = encode_ber(parse_filter("(!(cn=a))"))
        self.assertEqual(ber[0], 0xA2)
        self.assertEqual(decode_ber(ber)["child"]["attr"], "cn")

    def test_long_definite_length(self):
        node = parse_filter("(cn=" + "x" * 200 + ")")
        ber = encode_ber(node)
        # Value TLV uses long-form length 0x81 0xc8; AVA body is 4 + 203
        # = 207 (0xcf), so the outer A3 length is 0x81 0xcf.
        self.assertEqual(ber[0:3].hex(), "a381cf")
        decoded = decode_ber(ber)
        self.assertEqual(len(decoded["value"]), 200)
        self.assertEqual(encode_ber(decoded), ber)

    def test_decode_accepts_hex_string(self):
        node = decode_ber("a30d0402636e0407416c696365204c")
        self.assertEqual(node["value"], b"Alice L")

    def test_decode_rejects_truncated_and_garbage(self):
        for raw in [b"", b"\x00", bytes.fromhex("a303040263"), b"\xa3\x80"]:
            with self.subTest(raw=raw):
                with self.assertRaises(LdapFilterError):
                    decode_ber(raw)

    def test_all_ops_roundtrip_format(self):
        filters = [
            "(cn=Alice Lin)",
            "(mail=*)",
            "(level>=3)",
            "(level<=4)",
            "(cn~=alice)",
            "(cn=Lu\\c4\\8di\\c4\\87*\\28admin\\29)",
            "(cn=*admin*)",
            "(ou:dn:2.5.13.5:=SecOps)",
            "(cn:caseIgnoreMatch:=Alice)",
            "(&(|(ou:dn:2.5.13.5:=SecOps)(!(legacyFlag=true)))"
            "(cn=Lu\\c4\\8di\\c4\\87*\\28admin\\29)(level>=3)(mail=*))",
        ]
        for text in filters:
            with self.subTest(text=text):
                node = parse_filter(text)
                rt = decode_ber(encode_ber(node))
                # Parse the canonical rendering and re-encode; AST semantics
                # survive a full format -> parse -> encode -> decode cycle.
                canonical = format_filter(rt)
                again = decode_ber(encode_ber(parse_filter(canonical)))
                self.assertEqual(format_filter(again), canonical)


class ThreeValuedEvaluationTests(unittest.TestCase):
    SCHEMA = {
        "cn": {"syntax": "string", "case_exact": False,
               "ordering": True, "approx": True},
        "ou": {"syntax": "string", "case_exact": False,
               "ordering": True, "approx": False},
        "mail": {"syntax": "string", "case_exact": False,
                 "ordering": False, "approx": False},
        "level": {"syntax": "integer", "case_exact": True,
                  "ordering": True, "approx": False},
    }
    ENTRY = {
        "dn": "cn=Alice Core,ou=SecOps,dc=corp",
        "attrs": {
            "cn": ["Alice Core (admin)"],
            "ou": ["SecOps"],
            "mail": ["alice@corp.example"],
            "level": ["5"],
        },
    }

    def eval_text(self, text, entry=None, schema=None):
        return evaluate_filter(
            parse_filter(text), entry if entry is not None else self.ENTRY,
            self.SCHEMA if schema is None else schema,
        )

    def kleene_entry(self):
        # Entry whose cn is exactly "Alice", for precise Kleene truth tests.
        return {
            "dn": "cn=Alice,ou=SecOps,dc=corp",
            "attrs": {"cn": ["Alice"], "level": ["5"], "mail": ["a@x"],
                      "ou": ["SecOps"]},
        }

    def test_unknown_schema_attribute_is_undefined(self):
        self.assertEqual(self.eval_text("(legacyFlag=true)"), "UNDEFINED")
        # Without a schema every attribute defaults to case-insensitive string.
        self.assertEqual(
            evaluate_filter(parse_filter("(legacyFlag=true)"),
                            {"attrs": {"legacyFlag": ["true"]}}),
            "TRUE",
        )

    def test_kleene_not(self):
        entry = self.kleene_entry()
        self.assertEqual(
            evaluate_filter(parse_filter("(!(cn=Alice))"), entry, self.SCHEMA),
            "FALSE",
        )
        self.assertEqual(
            evaluate_filter(parse_filter("(!(cn=nobody))"), entry, self.SCHEMA),
            "TRUE",
        )
        self.assertEqual(
            evaluate_filter(parse_filter("(!(legacyFlag=true))"), entry,
                            self.SCHEMA),
            "UNDEFINED",
        )

    def test_kleene_and_or(self):
        entry = self.kleene_entry()
        def ev(text):
            return evaluate_filter(parse_filter(text), entry, self.SCHEMA)

        # TRUE AND UNDEFINED -> UNDEFINED
        self.assertEqual(ev("(&(cn=Alice)(legacyFlag=true))"), "UNDEFINED")
        # FALSE dominates UNDEFINED in AND
        self.assertEqual(ev("(&(cn=Nobody)(legacyFlag=true))"), "FALSE")
        # TRUE absorbs UNDEFINED in OR
        self.assertEqual(ev("(|(cn=Alice)(legacyFlag=true))"), "TRUE")
        # FALSE OR UNDEFINED -> UNDEFINED
        self.assertEqual(ev("(|(cn=Nobody)(legacyFlag=true))"), "UNDEFINED")
        # Full truth table sanity.
        self.assertEqual(ev("(&(cn=Alice)(level>=3))"), "TRUE")
        self.assertEqual(ev("(&(cn=Alice)(level>=9))"), "FALSE")
        self.assertEqual(ev("(|(cn=Nobody)(level>=3))"), "TRUE")
        self.assertEqual(ev("(|(cn=Nobody)(level>=9))"), "FALSE")

    def test_case_exact_schema(self):
        schema = {"cn": {"syntax": "string", "case_exact": True}}
        entry = {"attrs": {"cn": ["Alice"]}}
        self.assertEqual(
            evaluate_filter(parse_filter("(cn=Alice)"), entry, schema), "TRUE"
        )
        self.assertEqual(
            evaluate_filter(parse_filter("(cn=alice)"), entry, schema), "FALSE"
        )

    def test_integer_ordering_and_equality(self):
        self.assertEqual(self.eval_text("(level>=5)"), "TRUE")
        self.assertEqual(self.eval_text("(level>=6)"), "FALSE")
        self.assertEqual(self.eval_text("(level<=5)"), "TRUE")
        self.assertEqual(self.eval_text("(level=5)"), "TRUE")
        self.assertEqual(self.eval_text("(level=4)"), "FALSE")

    def test_ordering_disabled_is_undefined(self):
        # mail has ordering: false in SCHEMA.
        self.assertEqual(self.eval_text("(mail>=a)"), "UNDEFINED")
        self.assertEqual(self.eval_text("(mail<=z)"), "UNDEFINED")
        # Presence still works.
        self.assertEqual(self.eval_text("(mail=*)"), "TRUE")

    def test_approx_match_normalization(self):
        entry = {"attrs": {"cn": ["Alice-Lin!"]}}
        schema = {"cn": {"syntax": "string", "case_exact": False,
                         "ordering": True, "approx": True}}
        # Strip ASCII non-alphanumerics + case-fold.
        node = parse_filter("(cn~=alice lin)")
        self.assertEqual(evaluate_filter(node, entry, schema), "TRUE")
        self.assertEqual(
            evaluate_filter(parse_filter("(cn~=Bob)"), entry, schema), "FALSE"
        )
        # approx disabled -> ordinary case-insensitive equality.
        schema_no_approx = {"cn": {"syntax": "string", "case_exact": False,
                                   "approx": False}}
        # Punctuation/space differences are NOT normalized on the fallback.
        self.assertEqual(
            evaluate_filter(parse_filter("(cn~=Alice Lin)"), entry,
                            schema_no_approx),
            "FALSE",
        )
        self.assertEqual(
            evaluate_filter(parse_filter("(cn~=alice-lin!)"), entry,
                            schema_no_approx),
            "TRUE",
        )

    def test_substring_evaluation(self):
        # Entry cn is "Alice Core (admin)"; literal parens in the pattern
        # must be RFC 4515 hex-escaped.
        self.assertEqual(
            self.eval_text("(cn=Alice*admin)"), "FALSE"
        )  # candidate ends with ')' not 'admin'
        self.assertEqual(
            self.eval_text("(cn=Alice*\\28admin\\29)"), "TRUE"
        )
        self.assertEqual(
            self.eval_text("(cn=alice*core*\\28admin\\29)"), "TRUE"
        )
        self.assertEqual(
            self.eval_text("(cn=Bob*)"), "FALSE"
        )
        # Case-exact substring.
        schema = {"cn": {"syntax": "string", "case_exact": True}}
        entry = {"attrs": {"cn": ["Alice Core"]}}
        self.assertEqual(
            evaluate_filter(parse_filter("(cn=Alice*)"), entry, schema), "TRUE"
        )
        self.assertEqual(
            evaluate_filter(parse_filter("(cn=alice*)"), entry, schema), "FALSE"
        )

    def test_extensible_rules(self):
        dn_entry = {"dn": "cn=A,ou=SecOps,dc=corp",
                    "attrs": {"ou": ["SecOps"]}}
        # caseExactMatch OID with :dn checks RDN pairs.
        self.assertEqual(
            evaluate_filter(
                parse_filter("(ou:dn:2.5.13.5:=SecOps)"), dn_entry, self.SCHEMA
            ),
            "TRUE",
        )
        lower_dn = {"dn": "cn=A,ou=secops,dc=corp", "attrs": {}}
        self.assertEqual(
            evaluate_filter(
                parse_filter("(ou:dn:2.5.13.5:=SecOps)"), lower_dn, self.SCHEMA
            ),
            "FALSE",
        )
        # caseIgnoreMatch folds the RDN value.
        self.assertEqual(
            evaluate_filter(
                parse_filter("(ou:dn:2.5.13.2:=SecOps)"), lower_dn, self.SCHEMA
            ),
            "TRUE",
        )
        # Rule descriptor name works too.
        self.assertEqual(
            evaluate_filter(
                parse_filter("(ou:dn:caseExactMatch:=SecOps)"),
                dn_entry, self.SCHEMA,
            ),
            "TRUE",
        )

    def test_integer_and_octet_extensible_rules(self):
        int_entry = {"attrs": {"level": ["42"]}}
        schema = {"level": {"syntax": "integer"}}
        self.assertEqual(
            evaluate_filter(
                parse_filter("(level:2.5.13.14:=42)"), int_entry, schema
            ),
            "TRUE",
        )
        oct_entry = {"attrs": {"bin": [{"b64": "AAEC"}]}}
        schema_oct = {"bin": {"syntax": "octet"}}
        self.assertEqual(
            evaluate_filter(
                parse_filter("(bin:2.5.13.17:=\x00\x01\x02)"),
                oct_entry, schema_oct,
            ),
            "TRUE",
        )

    def test_unknown_and_incompatible_rules_undefined(self):
        entry = {"attrs": {"cn": ["Alice"]}}
        schema = {"cn": {"syntax": "string"}}
        self.assertEqual(
            evaluate_filter(
                parse_filter("(cn:9.9.9.9:=Alice)"), entry, schema
            ),
            "UNDEFINED",
        )
        # integerMatch on a string-syntax attribute is incompatible.
        self.assertEqual(
            evaluate_filter(
                parse_filter("(cn:2.5.13.14:=1)"), entry, schema
            ),
            "UNDEFINED",
        )

    def test_extensible_without_dn_uses_attribute_values(self):
        entry = {"dn": "cn=Other,ou=X,dc=corp", "attrs": {"cn": ["Alice"]}}
        schema = {"cn": {"syntax": "string", "case_exact": True}}
        self.assertEqual(
            evaluate_filter(parse_filter("(cn:2.5.13.5:=Alice)"), entry, schema),
            "TRUE",
        )
        self.assertEqual(
            evaluate_filter(parse_filter("(cn:2.5.13.5:=alice)"), entry, schema),
            "FALSE",
        )

    def test_b64_attribute_values(self):
        entry = {"attrs": {"cn": [{"b64": "QWxpY2U="}]}}  # Alice
        self.assertEqual(
            evaluate_filter(parse_filter("(cn=Alice)"), entry), "TRUE"
        )

    def test_known_attribute_absent_is_false(self):
        schema = {"cn": {"syntax": "string"}}
        entry = {"dn": "cn=Bob,dc=corp", "attrs": {"mail": ["b@x"]}}
        self.assertEqual(evaluate_filter(parse_filter("(cn=A)"), entry, schema),
                         "FALSE")
        self.assertEqual(evaluate_filter(parse_filter("(cn=*)"), entry, schema),
                         "FALSE")

    def test_dn_escaped_rdn_parsing(self):
        # Escaped comma inside an RDN value must not split the DN.
        dn = r"cn=Weird\, Name,ou=SecOps,dc=corp"
        entry = {"dn": dn, "attrs": {}}
        self.assertEqual(
            evaluate_filter(
                parse_filter("(ou:dn:2.5.13.5:=SecOps)"), entry, self.SCHEMA
            ),
            "TRUE",
        )
        cn_node = parse_filter(r"(cn:dn:2.5.13.2:=Weird, Name)")
        self.assertEqual(evaluate_filter(cn_node, entry, self.SCHEMA), "TRUE")


class FixtureAndCliTests(unittest.TestCase):
    def load_fixture(self, name):
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    def test_directory_audit_fixture_golden(self):
        case = self.load_fixture("directory_audit.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"], msg=report.get("error"))
        self.assertIsNone(report["error"])
        self.assertEqual(report["name"], "directory_audit")
        self.assertEqual(report["ber_hex"], AUDIT_HEX)
        self.assertEqual(report["roundtrip_filter"], AUDIT_ROUNDTRIP)
        self.assertEqual(report["evaluations"], {
            "cn=Lučić Core,ou=SecOps,dc=corp": "TRUE",
            "cn=Lučić Guest,ou=secops,dc=corp": "UNDEFINED",
            "cn=Jane Doe,ou=secops,dc=corp": "FALSE",
            "cn=Low Tier,ou=SecOps,dc=corp": "FALSE",
        })
        self.assertEqual(
            report["matched_dns"],
            ["cn=Lučić Core,ou=SecOps,dc=corp"],
        )

    def test_basic_eq_fixture(self):
        case = self.load_fixture("basic_eq.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"], msg=report.get("error"))
        self.assertEqual(
            report["ber_hex"], "a30f0402636e0409416c696365204c696e"
        )
        self.assertEqual(report["roundtrip_filter"], "(cn=Alice Lin)")
        self.assertEqual(report["evaluations"], {
            "cn=Alice Lin,ou=Eng,dc=corp": "TRUE",
            "cn=Bob Wu,ou=Ops,dc=corp": "FALSE",
        })
        self.assertEqual(
            report["matched_dns"], ["cn=Alice Lin,ou=Eng,dc=corp"]
        )

    def test_ber_hex_only_case(self):
        case = {
            "name": "ber_only",
            "ber_hex": "a30d0402636e0407416c696365204c",
            "entries": [
                {"dn": "cn=Alice L,dc=corp", "attrs": {"cn": ["Alice L"]}},
                {"dn": "cn=Bob,dc=corp", "attrs": {"cn": ["Bob"]}},
            ],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"], msg=report.get("error"))
        self.assertEqual(report["roundtrip_filter"], "(cn=Alice L)")
        self.assertEqual(report["evaluations"]["cn=Alice L,dc=corp"], "TRUE")
        self.assertEqual(report["matched_dns"], ["cn=Alice L,dc=corp"])

    def test_filter_ber_mismatch_reported_invalid(self):
        case = {
            "name": "mismatch",
            "filter": "(cn=A)",
            "ber_hex": "a3070402636e040142",  # (cn=B)
            "entries": [],
        }
        report = evaluate_case(case)
        self.assertFalse(report["valid"])
        self.assertIn("do not match", report["error"])
        self.assertIsNone(report["ber_hex"])
        self.assertEqual(report["matched_dns"], [])

    def test_invalid_filter_case_report_shape(self):
        report = evaluate_case({"name": "bad", "filter": "not a filter"})
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        self.assertIsNone(report["ber_hex"])
        self.assertIsNone(report["roundtrip_filter"])
        self.assertEqual(report["evaluations"], {})
        self.assertEqual(report["matched_dns"], [])

    def test_cli_main_exit_codes_and_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ldap_eval.main([
                str(FIXTURES / "directory_audit.json"),
                str(FIXTURES / "basic_eq.json"),
            ])
        self.assertEqual(code, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(r["valid"] for r in reports))
        self.assertEqual(reports[0]["name"], "directory_audit")

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(ldap_eval.main([]), 2)

    def test_cli_reports_failure_for_bad_case_file(self):
        tmp_dir = ROOT.parent / "tmp"
        context = (
            tempfile.TemporaryDirectory(dir=str(tmp_dir))
            if tmp_dir.is_dir()
            else tempfile.TemporaryDirectory()
        )
        with context as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"filter": "(unclosed"}), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = ldap_eval.main([str(bad)])
            self.assertEqual(code, 1)
            report = json.loads(buf.getvalue())[0]
            self.assertFalse(report["valid"])
            self.assertTrue(report["error"])


if __name__ == "__main__":
    unittest.main()
