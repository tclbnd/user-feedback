import unittest
from promqlx import run_scenario


class BasicPromQLTests(unittest.TestCase):
    def test_scalar_and_selector(self):
        series = [
            {"metric": {"__name__": "req_total", "job": "api"}, "samples": [[10, 5.0], [20, 15.0]]},
            {"metric": {"__name__": "req_total", "job": "web"}, "samples": [[10, 1.0], [20, 3.0]]},
        ]
        res = run_scenario(
            series,
            [
                {"op": "eval", "query": "12.5", "eval_time": 20},
                {"op": "eval", "query": 'req_total{job="api"}', "eval_time": 20},
            ],
        )
        self.assertEqual(res[0]["result_type"], "scalar")
        self.assertEqual(res[0]["value"], 12.5)
        self.assertEqual(len(res[1]["samples"]), 1)
        self.assertEqual(res[1]["samples"][0]["value"], 15.0)

    def test_simple_sum(self):
        series = [
            {"metric": {"__name__": "req_total", "job": "a"}, "samples": [[10, 2.0]]},
            {"metric": {"__name__": "req_total", "job": "b"}, "samples": [[10, 8.0]]},
        ]
        res = run_scenario(series, [{"op": "eval", "query": "sum(req_total)", "eval_time": 10}])
        self.assertEqual(res[0]["samples"], [{"metric": {}, "value": 10.0}])


if __name__ == "__main__":
    unittest.main()
