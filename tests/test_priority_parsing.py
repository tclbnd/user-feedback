"""RFC 8941 Structured Fields parsing as applied to RFC 9218 Priority values."""
import unittest

from h3prio import PriorityError, priority_from_field

DEFAULTS = {"urgency": 3, "incremental": False}


class LenientHeaderParsingTest(unittest.TestCase):
    """Request header field mode: RFC 9218 section 5.4 (malformed field ignored)."""

    def test_defaults_for_empty_value(self):
        self.assertEqual(priority_from_field(""), DEFAULTS)
        self.assertEqual(priority_from_field("   "), DEFAULTS)

    def test_urgency_and_bare_incremental(self):
        self.assertEqual(priority_from_field("u=0"), {"urgency": 0, "incremental": False})
        self.assertEqual(priority_from_field("u=7"), {"urgency": 7, "incremental": False})
        self.assertEqual(priority_from_field("u=4, i"), {"urgency": 4, "incremental": True})

    def test_explicit_boolean_incremental(self):
        self.assertEqual(priority_from_field("i=?1")["incremental"], True)
        self.assertEqual(priority_from_field("i=?0")["incremental"], False)
        self.assertEqual(
            priority_from_field("u=2, i=?0"), {"urgency": 2, "incremental": False}
        )

    def test_leading_trailing_ows_is_tolerated(self):
        self.assertEqual(priority_from_field("  u=1  "), {"urgency": 1, "incremental": False})

    def test_whitespace_between_members(self):
        self.assertEqual(
            priority_from_field("u=1,  i=?1"), {"urgency": 1, "incremental": True}
        )

    def test_uppercase_key_is_not_urgency(self):
        # RFC 8941 section 3.2 keys are case-sensitive; "U" is an unknown
        # member and must not be treated as "u" (RFC 9218 section 5.2).
        self.assertEqual(priority_from_field("U=0"), DEFAULTS)

    def test_unknown_members_are_ignored(self):
        # RFC 9218 section 5.2 / RFC 8941 section 3.2.
        self.assertEqual(
            priority_from_field('u=2, foo="bar", i'),
            {"urgency": 2, "incremental": True},
        )
        self.assertEqual(priority_from_field("x=10"), DEFAULTS)

    def test_member_parameters_are_accepted_but_ignored(self):
        # "i;progressive" is still a boolean-true "i" member.
        self.assertEqual(
            priority_from_field("u=4, i;progressive"),
            {"urgency": 4, "incremental": True},
        )
        # Parameters on "u" do not change the member's value.
        self.assertEqual(
            priority_from_field("u=2;label=1"), {"urgency": 2, "incremental": False}
        )

    def test_duplicate_key_uses_last_value(self):
        # RFC 8941 section 3.2 dictionary semantics: the last occurrence wins.
        self.assertEqual(
            priority_from_field("u=1, u=5"), {"urgency": 5, "incremental": False}
        )
        self.assertEqual(
            priority_from_field("i=?1, i=?0"), {"urgency": 3, "incremental": False}
        )

    def test_out_of_range_urgency_ignores_only_that_parameter(self):
        # RFC 9218 section 5.1: urgency outside 0..7 leaves the default
        # urgency in place rather than being clamped.
        self.assertEqual(priority_from_field("u=9, i"), {"urgency": 3, "incremental": True})
        self.assertEqual(priority_from_field("u=-1"), DEFAULTS)
        self.assertEqual(
            priority_from_field("u=99, u=2"), {"urgency": 2, "incremental": False}
        )

    def test_wrong_type_members_are_ignored_not_fatal(self):
        # Sections 5.1/5.4: only integers apply to "u", booleans to "i".
        self.assertEqual(priority_from_field('u="5"'), DEFAULTS)
        self.assertEqual(priority_from_field("u=?1"), DEFAULTS)
        self.assertEqual(priority_from_field("i=1"), DEFAULTS)
        self.assertEqual(priority_from_field("u=2.5"), {"urgency": 3, "incremental": False})
        self.assertEqual(priority_from_field("i=2.5"), DEFAULTS)

    def test_inner_lists_are_ignored_for_known_keys(self):
        self.assertEqual(priority_from_field("u=(1 2)"), DEFAULTS)
        self.assertEqual(priority_from_field("i=(?1 ?0)"), DEFAULTS)

    def test_malformed_field_falls_back_to_defaults(self):
        for bad in [
            "u=",                    # missing value
            "u=1,",                  # trailing comma
            "u=1,,i",                # empty member
            "?",                     # dangling boolean marker
            "?2",                    # boolean not 0/1
            "u=1 2",                 # trailing garbage
            'u="ab',                 # unterminated string
            "u=(1",                  # unterminated inner list
            "u=:abc",                # unterminated byte sequence
            "u=9999999999999999",    # 16-digit integer, RFC 8941 section 3.3.1
            "u=1.2345",              # >3 fractional digits, section 3.3.2
        ]:
            with self.subTest(bad=bad):
                self.assertEqual(priority_from_field(bad), DEFAULTS)

    def test_non_ascii_is_not_accepted(self):
        self.assertEqual(priority_from_field("ｕ=1"), DEFAULTS)  # fullwidth letter
        self.assertEqual(priority_from_field("u=１"), DEFAULTS)  # fullwidth digit


class StrictUpdateParsingTest(unittest.TestCase):
    """PRIORITY_UPDATE mode: RFC 9218 section 7.2 (parse failure is fatal)."""

    def test_valid_values_still_parse(self):
        self.assertEqual(
            priority_from_field("u=0, i=?1", strict=True),
            {"urgency": 0, "incremental": True},
        )
        # A bare member is boolean true (RFC 8941 section 3.2).
        self.assertEqual(
            priority_from_field("i", strict=True),
            {"urgency": 3, "incremental": True},
        )

    def test_malformed_value_raises_general_protocol_error(self):
        for bad in ["u=", "U=0, i", "u=1,", "?2", 'u="x', "u=1 2", "u=(1"]:
            with self.subTest(bad=bad):
                with self.assertRaises(PriorityError) as ctx:
                    priority_from_field(bad, strict=True)
                self.assertEqual(ctx.exception.code, "H3_GENERAL_PROTOCOL_ERROR")

    def test_out_of_range_urgency_is_not_a_parse_failure(self):
        # A syntactically valid dictionary whose u is out of range follows
        # section 5.1 parameter handling even inside an update frame.
        self.assertEqual(
            priority_from_field("u=9, i", strict=True),
            {"urgency": 3, "incremental": True},
        )

    def test_error_code_prefix_matches_readme_convention(self):
        with self.assertRaises(PriorityError) as ctx:
            priority_from_field("u=", strict=True)
        self.assertTrue(str(ctx.exception).startswith("H3_GENERAL_PROTOCOL_ERROR:"))


if __name__ == "__main__":
    unittest.main()
