import unittest
from smtpenv import parse_path, run_session


class BasicSmtpTest(unittest.TestCase):
    def test_simple_path(self):
        r = parse_path("<alice@Example.COM>", "mail_from")
        self.assertTrue(r["ok"])
        self.assertEqual(r["normalized"], "alice@example.com")

    def test_simple_session(self):
        res = run_session([
            "EHLO client.test",
            "MAIL FROM:<alice@example.com>",
            "RCPT TO:<bob@example.com>",
            "DATA",
            "Hello",
            ".",
            "QUIT",
        ])
        self.assertEqual(res["final_state"], "CLOSED")
        self.assertEqual(len(res["transactions"]), 1)
        self.assertEqual(res["transactions"][0]["body"], "Hello")


if __name__ == "__main__":
    unittest.main()
