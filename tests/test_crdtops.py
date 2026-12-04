import unittest
from crdtops import run_scenario


class BasicCRDTTests(unittest.TestCase):
    def test_pn_counter_basic(self):
        ops = [
            {"op": "inc", "replica": "r1", "delta": 4},
            {"op": "dec", "replica": "r1", "delta": 1},
            {"op": "query", "replica": "r1"},
        ]
        res = run_scenario("pn_counter", ["r1", "r2"], "add", ops)
        self.assertEqual(res[2]["value"], 3)

    def test_unknown_replica_error(self):
        res = run_scenario("pn_counter", ["r1"], "add", [{"op": "query", "replica": "ghost"}])
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["error_code"], "UNKNOWN_REPLICA")


if __name__ == "__main__":
    unittest.main()
