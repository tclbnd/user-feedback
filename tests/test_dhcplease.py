import json
import unittest
from pathlib import Path

from dhcplease import LeaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicLeaseTest(unittest.TestCase):
    def test_basic_offer_and_ack(self):
        rep = load("basic_dhcplease.json")
        self.assertEqual([r["reply"] for r in rep["results"]],
                         ["OFFER", "OFFER", "ACK", "ACK", "STATUS", "ACK", "RELEASED"])
        self.assertEqual([r["ip"] for r in rep["results"][:2]], ["192.168.10.100", "192.168.10.101"])

    def test_renew_timers(self):
        rep = load("basic_dhcplease.json")
        self.assertEqual(rep["leases"], [{"ip": "192.168.10.100", "mac": "00:1a:2b:3c:4d:01", "start": 1900,
                                          "t1": 3700, "t2": 5050, "expires": 5500}])
        self.assertEqual(rep["results"][4]["phase"], "BOUND")

    def test_rejects_missing_events(self):
        with self.assertRaises(LeaseError):
            evaluate_case({"name": "t", "server_id": "10.0.0.1",
                           "subnets": [{"cidr": "10.0.0.0/24", "pool": ["10.0.0.5", "10.0.0.9"]}], "events": []})


if __name__ == "__main__":
    unittest.main()
