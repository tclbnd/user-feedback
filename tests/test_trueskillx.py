from pathlib import Path
import unittest

from trueskillx import replay
from trueskillx_check import check


class ArenaPreviewTests(unittest.TestCase):
    def test_starting_arena(self):
        status, report = check(Path("fixtures/basic_trueskillx.json"))
        self.assertEqual(status, 0)
        self.assertEqual([row["player_id"] for row in report["leaderboard"]],
                         ["drift", "aurora", "zephyr"])

    def test_seed_rating(self):
        report = replay({"players": {"spruce": {"mu": 15, "sigma": 2}},
                         "settings": {"k": 2}, "events": []})
        self.assertEqual(report["leaderboard"],
                         [{"player_id": "spruce", "mu": 15, "sigma": 2, "conservative": 11}])

    def test_missing_fixture(self):
        self.assertEqual(check(Path("fixtures")), (1, {"error": "INVALID_FIXTURE"}))


if __name__ == "__main__":
    unittest.main()
