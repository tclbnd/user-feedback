import unittest
from yamlcore import parse_yaml_stream


class BasicYamlTest(unittest.TestCase):
    def test_flat_mapping(self):
        r = parse_yaml_stream("service: api\nport: 8080\nenabled: true\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["documents"], [{"service": "api", "port": 8080, "enabled": True}])

    def test_empty_stream(self):
        r = parse_yaml_stream("# comment only\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["documents"], [])


if __name__ == "__main__":
    unittest.main()
