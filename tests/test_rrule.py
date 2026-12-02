import json
from pathlib import Path
import unittest

from rrulesched import expand_schedule


class BasicRRuleTests(unittest.TestCase):
    def test_basic_daily_fixture(self):
        raw = json.loads((Path(__file__).resolve().parent.parent / "fixtures/basic_daily.json").read_text(encoding="utf-8"))
        res = expand_schedule(raw)
        self.assertTrue(res["valid"])
        self.assertEqual(
            res["occurrences"],
            [
                "2026-03-01T08:00:00Z",
                "2026-03-03T08:00:00Z",
                "2026-03-05T08:00:00Z",
                "2026-03-07T08:00:00Z",
            ],
        )

    def test_simple_weekly_step(self):
        res = expand_schedule({
            "name": "wk",
            "dtstart": "2026-01-05T09:00:00Z",
            "rrule": "FREQ=WEEKLY;COUNT=3",
        })
        self.assertTrue(res["valid"])
        self.assertEqual(
            res["occurrences"],
            ["2026-01-05T09:00:00Z", "2026-01-12T09:00:00Z", "2026-01-19T09:00:00Z"],
        )


if __name__ == "__main__":
    unittest.main()
