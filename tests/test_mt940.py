import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mt940 import FormatError, audit  # noqa: E402

FIXTURES = ROOT / "fixtures"
CHECK = ROOT / "mt940_check.py"


def issue_triples(result):
    return [(item["page"], item["line"], item["code"]) for item in result["issues"]]


class ShippedSmokeTests(unittest.TestCase):
    def test_booked_credit(self):
        text = (":20:DAY\n:25:ACCT\n:28C:4\n:60F:C261201EUR10,00\n"
                ":61:261202C2,50NTRFJOB\n:62F:C261202EUR12,50\n")
        page = audit(text)["pages"][0]
        self.assertEqual(page["computed"], "12.5")
        self.assertEqual(page["transactions"][0]["reference"], "JOB")

    def test_basic_memo(self):
        text = (":20:DAY\n:25:ACCT\n:28C:4\n:60F:C261201EUR1,00\n"
                ":61:261202D1,00NTRFJOB\n:86:invoice\n:62F:C261202EUR0,00\n")
        self.assertEqual(audit(text)["pages"][0]["transactions"][0]["memo"], "invoice")


class ReversalAndSignTest(unittest.TestCase):
    def test_rc_posts_as_debit_and_ties_to_closing(self):
        # The Friday case from fixtures/daily.mt940: the RC reversal used to
        # be read as a credit, pushing the computed balance to 90.05 while
        # the bank closing was 87.55.
        text = (
            ":20:DOCK-126\n:25:NL19DOCK623\n:28C:348\n"
            ":60F:C261204EUR100,00\n"
            ":61:2612051205D11,20NTRFCNTR-7//R0082\n"
            ":86:Containers for pier two\nDelivered against ticket 114\n"
            ":61:261205RC1,25NTRFCNTR-8\n"
            ":86:Reverse duplicate fee\n"
            ":62F:C261205EUR87,55\n-\n"
        )
        result = audit(text)
        self.assertEqual(result["issues"], [])
        page = result["pages"][0]
        first, reversal = page["transactions"]
        self.assertEqual(first["mark"], "D")
        self.assertEqual(first["entry_date"], "2026-12-05")
        self.assertEqual(first["amount"], "-11.2")
        self.assertEqual(first["running"], "88.8")
        self.assertEqual(first["memo"], "Containers for pier two\nDelivered against ticket 114")
        self.assertEqual(first["bank_reference"], "R0082")
        self.assertEqual(reversal["mark"], "RC")
        self.assertIsNone(reversal["entry_date"])
        self.assertEqual(reversal["amount"], "-1.25")
        self.assertEqual(reversal["running"], "87.55")
        self.assertEqual(page["opening"]["amount"], "100")
        self.assertEqual(page["closing"]["amount"], "87.55")
        self.assertEqual(page["computed"], "87.55")

    def test_rd_posts_as_credit_with_debit_opening(self):
        # fixtures/pages.mt940 page 1/2: a D opening balance is negative and
        # the RD reversal of a debit fee returns the money.
        text = (
            ":20:HBR-91-A\n:25:NL20HBR1200\n:28C:19/1\n"
            ":60F:D261204EUR3,25\n:61:261205C4,60NTRFNET-65\n"
            ":62M:C261205EUR1,35\n-\n"
            ":20:HBR-91-B\n:25:NL20HBR1200\n:28C:19/2\n"
            ":60M:C261205EUR1,35\n:61:261205RD0,35NINTFEE-32\n"
            ":86:Reversal approved\nApproval 131\n"
            ":62F:C261205EUR1,70\n-\n"
        )
        result = audit(text)
        self.assertEqual(result["issues"], [])
        first_page, second_page = result["pages"]
        self.assertEqual(first_page["opening"]["amount"], "-3.25")
        self.assertEqual(first_page["transactions"][0]["running"], "1.35")
        self.assertEqual(first_page["computed"], "1.35")
        reversal = second_page["transactions"][0]
        self.assertEqual(reversal["mark"], "RD")
        self.assertEqual(reversal["amount"], "0.35")
        self.assertEqual(reversal["running"], "1.7")
        self.assertEqual(reversal["memo"], "Reversal approved\nApproval 131")
        self.assertEqual(second_page["computed"], "1.7")


class DateAndAmountTest(unittest.TestCase):
    def test_entry_date_uses_nearest_year(self):
        text = (
            ":20:P\n:25:ACCT\n:28C:1\n:60F:C260101EUR0,00\n"
            ":61:2601021231C1,00NTRFX\n:62F:C260102EUR1,00\n"
        )
        tx = audit(text)["pages"][0]["transactions"][0]
        self.assertEqual(tx["value_date"], "2026-01-02")
        self.assertEqual(tx["entry_date"], "2025-12-31")

    def test_one_cent_mismatch_is_located(self):
        text = (
            ":20:P\n:25:ACCT\n:28C:1\n:60F:C260101EUR1,00\n"
            ":62F:C260101EUR1,01\n"
        )
        result = audit(text)
        page = result["pages"][0]
        self.assertEqual(page["computed"], "1")
        self.assertEqual(page["closing"]["amount"], "1.01")
        self.assertEqual(issue_triples(result), [(1, 5, "balance")])

    def test_comma_decimals_are_exact(self):
        text = (
            ":20:P\n:25:ACCT\n:28C:1\n:60F:C260101EUR100,00\n"
            ":61:260102D0,10NTRFA\n:61:260102D0,20NTRFB\n"
            ":61:260102D0,30NTRFC\n:62F:C260102EUR99,40\n"
        )
        page = audit(text)["pages"][0]
        self.assertEqual([tx["running"] for tx in page["transactions"]],
                         ["99.9", "99.7", "99.4"])
        self.assertEqual(page["computed"], "99.4")
        self.assertEqual(audit(text)["issues"], [])


class MemoTest(unittest.TestCase):
    def test_three_line_memo_stays_on_its_transaction(self):
        text = (
            ":20:P\n:25:ACCT\n:28C:1\n:60F:C260101EUR1,00\n"
            ":61:260102C1,00NTRFX\n:86:first line\nsecond line\nthird line\n"
            ":62F:C260102EUR2,00\n"
        )
        memo = audit(text)["pages"][0]["transactions"][0]["memo"]
        self.assertEqual(memo, "first line\nsecond line\nthird line")

    def test_terminator_dash_is_not_memo_text(self):
        text = (
            ":20:P\n:25:ACCT\n:28C:1\n:60F:C260101EUR1,00\n"
            ":61:260102C1,00NTRFX\n:86:note\n-\n"
        )
        # No closing tag: the page still parses and the '-' is not appended.
        memo = audit(text)["pages"][0]["transactions"][0]["memo"]
        self.assertEqual(memo, "note")


class PageIdentityTest(unittest.TestCase):
    def test_gap_fixture_reports_each_problem_with_page_and_line(self):
        text = (FIXTURES / "gap.mt940").read_text(encoding="utf-8")
        result = audit(text)
        self.assertEqual(issue_triples(result), [
            (2, 8, "account"),
            (2, 9, "sequence"),
            (2, 10, "carry"),
            (2, 11, "balance"),
        ])

    def test_duplicate_reference_and_duplicate_sequence(self):
        page = (
            ":20:DUP\n:25:ACCT\n:28C:5/1\n:60F:C260101EUR1,00\n"
            ":62F:C260101EUR1,00\n-\n"
        )
        result = audit(page + page)
        self.assertEqual(issue_triples(result), [
            (2, 7, "duplicate_reference"),
            (2, 9, "sequence"),
        ])

    def test_different_statement_number_is_reported(self):
        text = (
            ":20:A\n:25:ACCT\n:28C:10/1\n:60F:C260101EUR1,00\n"
            ":62F:C260101EUR1,00\n-\n"
            ":20:B\n:25:ACCT\n:28C:11/1\n:60F:C260101EUR1,00\n"
            ":62F:C260101EUR1,00\n-\n"
        )
        self.assertEqual(issue_triples(audit(text)), [(2, 9, "statement")])

    def test_account_mismatch_on_continuation_page(self):
        text = (
            ":20:A\n:25:ACCT-ONE\n:28C:7/1\n:60F:C260101EUR1,00\n"
            ":62M:C260101EUR1,00\n-\n"
            ":20:B\n:25:ACCT-TWO\n:28C:7/2\n:60M:C260101EUR1,00\n"
            ":62F:C260101EUR1,00\n-\n"
        )
        self.assertEqual(issue_triples(audit(text)), [(2, 8, "account")])

    def test_missing_first_page_sequence(self):
        text = (
            ":20:A\n:25:ACCT\n:28C:7/2\n:60M:C260101EUR1,00\n"
            ":62F:C260101EUR1,00\n-\n"
        )
        self.assertEqual([c for _p, _l, c in issue_triples(audit(text))], ["sequence"])

    def test_wrong_opening_tag_on_first_page(self):
        text = (
            ":20:P1\n:25:ACCT\n:28C:9/1\n:60M:C260101EUR1,00\n"
            ":62M:C260101EUR1,00\n-\n"
            ":20:P2\n:25:ACCT\n:28C:9/2\n:60M:C260101EUR1,00\n"
            ":62F:C260101EUR1,00\n-\n"
        )
        self.assertEqual(issue_triples(audit(text)), [(1, 4, "opening_tag")])

    def test_wrong_closing_tag_on_last_page(self):
        text = (
            ":20:P1\n:25:ACCT\n:28C:9/1\n:60F:C260101EUR1,00\n"
            ":62M:C260101EUR1,00\n-\n"
            ":20:P2\n:25:ACCT\n:28C:9/2\n:60M:C260101EUR1,00\n"
            ":62M:C260101EUR1,00\n-\n"
        )
        self.assertEqual(issue_triples(audit(text)), [(2, 11, "closing_tag")])

    def test_currency_mismatch_between_balances(self):
        text = (
            ":20:P\n:25:ACCT\n:28C:1\n:60F:C260101EUR1,00\n"
            ":62F:C260101USD1,00\n"
        )
        self.assertEqual(issue_triples(audit(text)), [(1, 5, "currency")])

    def test_transaction_funds_code_parsed_and_checked(self):
        text = (
            ":20:P\n:25:ACCT\n:28C:1\n:60F:C260101EUR1,00\n"
            ":61:260102CUSD1,00NTRFX\n:62F:C260102EUR2,00\n"
        )
        result = audit(text)
        self.assertEqual(result["pages"][0]["transactions"][0]["funds_code"], "USD")
        self.assertEqual(issue_triples(result), [(1, 5, "currency")])

    def test_carry_break_to_cent(self):
        text = (
            ":20:A\n:25:ACCT\n:28C:1/1\n:60F:C260101EUR10,00\n"
            ":62M:C260101EUR10,00\n-\n"
            ":20:B\n:25:ACCT\n:28C:1/2\n:60M:C260101EUR10,01\n"
            ":62F:C260101EUR10,01\n-\n"
        )
        self.assertEqual(issue_triples(audit(text)), [(2, 10, "carry")])


class MixedNewlineTest(unittest.TestCase):
    def test_inline_mixed_lf_crlf_cr(self):
        first = "\n".join([
            ":20:A", ":25:ACCT", ":28C:1/1", ":60F:C260101EUR1,00",
            ":61:260102C1,00NTRFX", ":86:first", "second",
            ":62M:C260102EUR2,00", "-",
        ]) + "\n"
        second = "\r\n".join([
            ":20:B", ":25:ACCT", ":28C:1/2", ":60M:C260102EUR2,00",
            ":61:260103D0,50NTRFY", ":86:note", "line two",
            ":62M:C260103EUR1,50", "-",
        ]) + "\r\n"
        third = "\r".join([
            ":20:C", ":25:ACCT", ":28C:1/3", ":60M:C260103EUR1,50",
            ":61:260104RD0,50NTRFZ", ":86:rev", "extra",
            ":62F:C260104EUR2,00", "-",
        ]) + "\r"
        result = audit(first + second + third)
        self.assertEqual(len(result["pages"]), 3)
        self.assertEqual(result["pages"][0]["transactions"][0]["memo"], "first\nsecond")
        self.assertEqual(result["pages"][1]["transactions"][0]["memo"], "note\nline two")
        self.assertEqual(result["pages"][2]["transactions"][0]["memo"], "rev\nextra")
        self.assertEqual(result["pages"][2]["transactions"][0]["amount"], "0.5")
        self.assertEqual(result["pages"][2]["computed"], "2")
        self.assertEqual(result["issues"], [])

    def test_mixed_fixture_file_replays_clean(self):
        text = (FIXTURES / "mixed.mt940").read_text(encoding="utf-8")
        result = audit(text)
        self.assertEqual([p["reference"] for p in result["pages"]],
                         ["MIX-77-A", "MIX-77-B", "MIX-77-C"])
        self.assertEqual(result["issues"], [])
        page_a = result["pages"][0]
        self.assertEqual([tx["running"] for tx in page_a["transactions"]],
                         ["950", "1000", "950"])
        self.assertIn("Third line of the note",
                      result["pages"][2]["transactions"][0]["memo"])


class FormatErrorTest(unittest.TestCase):
    def test_unreadable_transaction_reports_line(self):
        with self.assertRaises(FormatError) as caught:
            audit(":20:P\n:25:A\n:28C:1\n:60F:C260101EUR1,00\n:61:garbage\n")
        self.assertEqual(caught.exception.line, 5)

    def test_unreadable_balance_reports_line(self):
        with self.assertRaises(FormatError) as caught:
            audit(":20:P\n:25:A\n:28C:1\n:60F:bogus\n")
        self.assertEqual(caught.exception.line, 4)


class CliTest(unittest.TestCase):
    def run_checker(self, path):
        return subprocess.run(
            [sys.executable, "-B", str(CHECK), str(path)],
            capture_output=True, text=True, cwd=str(ROOT),
        )

    def test_shipped_fixtures_exit_zero_and_match(self):
        expectations = {
            "daily.mt940": [],
            "pages.mt940": [],
            "gap.mt940": ["account", "sequence", "carry", "balance"],
            "mixed.mt940": [],
        }
        for name, codes in expectations.items():
            with self.subTest(fixture=name):
                proc = self.run_checker(FIXTURES / name)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual([i["code"] for i in payload["issues"]], codes)
                json.dumps(payload, ensure_ascii=False)

    def test_missing_file_reports_input_error(self):
        proc = self.run_checker(FIXTURES / "does-not-exist.mt940")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "input"})

    def test_corrupt_file_reports_format_line(self):
        with tempfile.NamedTemporaryFile("w", suffix=".mt940", delete=False,
                                         encoding="utf-8", dir=str(ROOT)) as handle:
            handle.write(":20:P\n:61:garbage\n")
            path = handle.name
        try:
            proc = self.run_checker(path)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stdout),
                             {"error": "format", "line": 2})
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
