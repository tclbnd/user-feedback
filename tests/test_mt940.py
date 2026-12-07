import unittest

from mt940 import audit


class PageTest(unittest.TestCase):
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
