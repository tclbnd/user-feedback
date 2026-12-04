import unittest

from zonecheck import audit_zone, parse_zone


class TestZoneCheckBasic(unittest.TestCase):
    def test_basic_parse_and_audit_clean(self):
        text = (
            "$TTL 600\n"
            "@ IN SOA ns1.example.com. hostmaster.example.com. 2026120501 3600 900 1209600 300\n"
            "  IN NS ns1.example.com.\n"
            "ns1 IN A 192.0.2.10\n"
        )
        p = parse_zone(text, "example.com.", 300)
        self.assertTrue(p["ok"])
        self.assertEqual(len(p["records"]), 3)
        a = audit_zone(text, "example.com.", 300)
        self.assertTrue(a["ok"])
        self.assertEqual(a["issue_count"], 0)

    def test_basic_cname_coexistence(self):
        text = (
            "@ 300 IN SOA ns1.example.com. admin.example.com. 1 3600 600 86400 300\n"
            "alias 300 IN CNAME target.example.com.\n"
            "alias 300 IN A 192.0.2.5\n"
        )
        a = audit_zone(text, "example.com.", 300)
        codes = {item["code"] for item in a["issues"]}
        self.assertIn("CNAME_COEXISTENCE", codes)


if __name__ == "__main__":
    unittest.main()
