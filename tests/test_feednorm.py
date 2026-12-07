import json
import unittest
from pathlib import Path

from feednorm import FeedError, normalize_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return normalize_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicFeedsTest(unittest.TestCase):
    def test_sources(self):
        rep = load("basic_feeds.json")
        self.assertEqual([(s["id"], s["format"], s["count"]) for s in rep["sources"]],
                         [("news", "rss", 2), ("blog", "atom", 2)])

    def test_timeline_order(self):
        rep = load("basic_feeds.json")
        self.assertEqual([e["title"] for e in rep["entries"]],
                         ["Release 2.4", "Rate decision announced", "Weather update", "We are hiring"])
        self.assertEqual(rep["duplicates"], 0)

    def test_utc_times(self):
        rep = load("basic_feeds.json")
        weather = rep["entries"][2]
        self.assertEqual(weather["updated"], "2026-03-02T17:00:00Z")
        self.assertEqual(weather["link"], "https://news.example.com/2026/03/weather")
        self.assertIsNone(rep["entries"][3]["published"])

    def test_missing_sources(self):
        with self.assertRaises(FeedError):
            normalize_case({"name": "empty", "sources": []})


if __name__ == "__main__":
    unittest.main()
