import unittest

from nmea0183 import scan


class CaptureTests(unittest.TestCase):
    def test_empty_capture(self):
        self.assertEqual(scan(b"\n\r\n"), {"navigation": [], "ais": [], "issues": []})

    def test_track_and_speed(self):
        row = b"$GPVTG,123.5,T,,M,2.0,N,3.7,K,A*0E\r\n"
        report = scan(row)
        self.assertEqual(report["issues"], [])
        record, = report["navigation"]
        self.assertEqual((record["course_deg"], record["speed_knots"], record["speed_kmh"]),
                         (123.5, 2, 3.7))

    def test_bad_line_is_reported(self):
        self.assertEqual(scan(b"\nformatter log\n")["issues"], [{"line": 2, "error": "FRAME"}])
