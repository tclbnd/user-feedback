import unittest

from iso8583pay import parse_message


class TestIso8583Smoke(unittest.TestCase):
    def test_basic_ascii_fields(self):
        res = parse_message({
            "name": "smoke_basic",
            "hex": "0210000000000ec080003230323631323032303030314155544830313030504f5330303030314d45524348414e5430303030303031313536",
        })
        self.assertTrue(res["valid"])
        self.assertEqual(res["mti"], "0210")
        self.assertEqual(res["fields"]["39"], "00")
        self.assertEqual(res["fields"]["49"], "156")

    def test_short_message_rejected(self):
        res = parse_message({"name": "smoke_short", "hex": "0200"})
        self.assertFalse(res["valid"])
        self.assertTrue(res["error"])


if __name__ == "__main__":
    unittest.main()
