import unittest

from gpxtrack import summarize


class ImportTests(unittest.TestCase):
    def test_empty_segment_is_reported(self):
        data = b'''<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1">
          <trk><name>north</name><trkseg/></trk>
        </gpx>'''
        track = summarize(data)["tracks"][0]
        self.assertEqual(track["name"], "north")
        self.assertEqual(track["segments"][0], {
            "raw": 0, "kept": [], "simplified": [], "rejected": [],
            "distance_m": 0.0, "ascent_m": 0.0, "descent_m": 0.0,
        })

    def test_invalid_root(self):
        with self.assertRaises(ValueError):
            summarize(b"<report/>")
