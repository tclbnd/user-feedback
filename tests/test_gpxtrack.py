import math
import unittest

from gpxtrack import Point, RADIUS, clean, distance, elevation_change, \
    simplify, summarize


def gpx(tracks):
    body = "".join(tracks)
    return ('<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1">'
            + body + "</gpx>").encode()


def pt(lat, lon, ele=None, time=None):
    ele_xml = "<ele>%s</ele>" % ele if ele is not None else ""
    time_xml = "<time>%s</time>" % time if time is not None else ""
    return '<trkpt lat="%s" lon="%s">%s%s</trkpt>' % (
        lat, lon, ele_xml, time_xml)


def track(name, *segments):
    segs = "".join("<trkseg>%s</trkseg>" % s for s in segments)
    return "<trk><name>%s</name>%s</trk>" % (name, segs)


def ep(ele):
    return Point(0, 0.0, 0.0, ele, None)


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


class DistanceTests(unittest.TestCase):
    def test_haversine_equator_degree(self):
        d = distance(Point(0, 0.0, 0.0, None, None),
                     Point(0, 1.0, 0.0, None, None))
        self.assertAlmostEqual(d, RADIUS * math.radians(1.0), places=6)

    def test_haversine_wraps_antimeridian(self):
        west = Point(0, 60.0, 179.998, None, None)
        east = Point(0, 60.0, -180.0, None, None)
        mirror = Point(0, 60.0, 180.0, None, None)
        self.assertAlmostEqual(distance(west, east),
                               distance(west, mirror), places=6)
        self.assertLess(distance(west, east), 112.0)

    def test_identical_points_are_zero(self):
        p = Point(0, 5.0, 7.0, None, None)
        self.assertEqual(distance(p, p), 0.0)


class CleaningTests(unittest.TestCase):
    def _reasons(self, xml_segment, max_speed=30.0):
        report = summarize(gpx([track("t", xml_segment)]),
                           max_speed=max_speed)
        seg = report["tracks"][0]["segments"][0]
        return seg

    def test_malformed_field_reasons(self):
        seg = self._reasons(
            pt("x", 0) + pt(1, 1, ele="bad") + pt(2, 2, time="nope")
            + pt(3, 3, ele=1, time="2026-01-01T00:00:00Z"))
        self.assertEqual(seg["rejected"], [
            {"index": 0, "reason": "coordinate"},
            {"index": 1, "reason": "elevation"},
            {"index": 2, "reason": "timestamp"},
        ])
        self.assertEqual(seg["kept"], [3])

    def test_non_finite_coordinate_is_rejected(self):
        seg = self._reasons(pt("nan", 0) + pt(1, 1))
        self.assertEqual(seg["rejected"],
                         [{"index": 0, "reason": "coordinate"}])

    def test_backwards_time_rejected_then_processing_continues(self):
        seg = self._reasons(
            pt(0, 0, time="2026-01-01T00:00:10Z")
            + pt(1, 1, time="2026-01-01T00:00:05Z")
            + pt(0.0001, 0.0001, time="2026-01-01T00:00:12Z"))
        self.assertEqual(seg["rejected"],
                         [{"index": 1, "reason": "time"}])
        self.assertEqual(seg["kept"], [0, 2])

    def test_equal_timestamps_are_not_backwards(self):
        seg = self._reasons(
            pt(0, 0, time="2026-01-01T00:00:10Z")
            + pt(0.0001, 0.0001, time="2026-01-01T00:00:10Z"))
        self.assertEqual(seg["rejected"], [])
        self.assertEqual(seg["kept"], [0, 1])

    def test_speed_teleport_rejected_and_later_point_kept(self):
        seg = self._reasons(
            pt(0, 0, time="2026-01-01T00:00:00Z")
            + pt(0, 0.01, time="2026-01-01T00:00:01Z")
            + pt(0, 0.0001, time="2026-01-01T00:00:11Z"))
        self.assertEqual(seg["rejected"],
                         [{"index": 1, "reason": "speed"}])
        self.assertEqual(seg["kept"], [0, 2])

    def test_missing_time_stays_and_uses_last_valid_time(self):
        seg = self._reasons(
            pt(0, 0, time="2026-01-01T00:00:00Z")
            + pt(0.0001, 0.0001)
            + pt(0, 0.01, time="2026-01-01T00:00:10Z"))
        self.assertEqual(seg["kept"], [0, 1])
        self.assertEqual(seg["rejected"],
                         [{"index": 2, "reason": "speed"}])

    def test_kept_and_rejected_partition_raw_positions(self):
        seg = self._reasons(
            pt("bad", 0)
            + pt(0, 0, time="2026-01-01T00:00:00Z")
            + pt(0, 0.01, time="2026-01-01T00:00:01Z")
            + pt(0, 0.0002, time="2026-01-01T00:00:00Z")
            + pt(0, 0.0003, time="2026-01-01T00:00:05Z"))
        self.assertEqual(seg["raw"], 5)
        self.assertEqual(sorted(seg["kept"]
                                + [r["index"] for r in seg["rejected"]]),
                         [0, 1, 2, 3, 4])

    def test_clean_resets_per_segment(self):
        points, rejected = clean([], 30.0)
        self.assertEqual(points, [])
        self.assertEqual(rejected, [])


class ElevationTests(unittest.TestCase):
    def test_small_jitter_inside_dead_zone_is_ignored(self):
        up, down = elevation_change(
            [ep(10), ep(11), ep(10), ep(11), ep(10)], 3.0)
        self.assertEqual((up, down), (0.0, 0.0))

    def test_small_steps_accumulate_across_dead_zone(self):
        up, down = elevation_change(
            [ep(10), ep(11), ep(12), ep(14)], 3.0)
        self.assertEqual((up, down), (4.0, 0.0))

    def test_reversal_settles_to_peak_then_valley(self):
        up, down = elevation_change(
            [ep(10), ep(14), ep(13), ep(9)], 3.0)
        self.assertEqual((up, down), (4.0, 5.0))

    def test_pullback_inside_dead_zone_does_not_turn(self):
        up, down = elevation_change(
            [ep(10), ep(15), ep(14), ep(16)], 3.0)
        self.assertEqual(down, 0.0)
        self.assertEqual(up, 6.0)

    def test_missing_elevation_restarts_filter(self):
        up, down = elevation_change(
            [ep(10), ep(14), Point(0, 0.0, 0.0, None, None), ep(9)], 3.0)
        self.assertEqual((up, down), (4.0, 0.0))

    def test_zero_threshold_counts_every_reversal(self):
        up, down = elevation_change([ep(10), ep(12), ep(11)], 0.0)
        self.assertEqual((up, down), (2.0, 1.0))

    def test_no_elevation_samples(self):
        points = [Point(i, 0.0, 0.0, None, None) for i in range(3)]
        self.assertEqual(elevation_change(points, 3.0), (0.0, 0.0))


class SimplifyTests(unittest.TestCase):
    def _points(self, coords):
        return [Point(i, lat, lon, None, None)
                for i, (lat, lon) in enumerate(coords)]

    def test_endpoints_always_kept(self):
        coords = [(0, 0), (0, 0.001), (0, 0.002)]
        ids = simplify(self._points(coords), 15.0)
        self.assertEqual(ids[0], 0)
        self.assertEqual(ids[-1], 2)

    def test_collinear_middle_point_dropped(self):
        coords = [(0, 0), (0, 0.001), (0, 0.002)]
        self.assertEqual(simplify(self._points(coords), 15.0), [0, 2])

    def test_hairpin_is_not_flattened(self):
        coords = [(0, 0), (0, 0.002), (0, 0)]
        self.assertEqual(simplify(self._points(coords), 15.0),
                         [0, 1, 2])

    def test_zero_tolerance_keeps_non_collinear_points(self):
        coords = [(0, 0), (0.0001, 0.0001), (0, 0.002)]
        self.assertEqual(simplify(self._points(coords), 0.0),
                         [0, 1, 2])

    def test_simplified_is_subset_of_kept_source_indices(self):
        data = gpx([track("t",
                          pt(0, 0, time="2026-01-01T00:00:00Z")
                          + pt(0, 0.01, time="2026-01-01T00:00:01Z")
                          + pt(0, 0.002, time="2026-01-01T00:00:05Z")
                          + pt(0, 0, time="2026-01-01T00:00:09Z"))])
        seg = summarize(data)["tracks"][0]["segments"][0]
        self.assertTrue(set(seg["simplified"]).issubset(set(seg["kept"])))
        self.assertEqual(seg["simplified"][0], seg["kept"][0])
        self.assertEqual(seg["simplified"][-1], seg["kept"][-1])


class SegmentTests(unittest.TestCase):
    def test_segments_are_never_joined(self):
        data = gpx([track("split",
                          pt(0, 0) + pt(0, 0.001),
                          pt(10, 10) + pt(10, 10.001))])
        report = summarize(data)
        trk = report["tracks"][0]
        seg_total = sum(s["distance_m"] for s in trk["segments"])
        self.assertEqual(trk["distance_m"], seg_total)
        self.assertEqual(trk["ascent_m"],
                         sum(s["ascent_m"] for s in trk["segments"]))

    def test_identically_named_tracks_report_separately(self):
        data = gpx([track("same", pt(0, 0) + pt(0, 0.001)),
                    track("same", pt(5, 5) + pt(5, 5.001))])
        report = summarize(data)
        self.assertEqual(len(report["tracks"]), 2)
        self.assertEqual([t["name"] for t in report["tracks"]],
                         ["same", "same"])
        self.assertNotEqual(report["tracks"][0]["distance_m"], 0.0)
        self.assertNotEqual(report["tracks"][1]["distance_m"], 0.0)

    def test_unnamed_track_has_empty_name(self):
        data = b'<gpx xmlns="http://www.topografix.com/GPX/1/1">' \
               b"<trk><trkseg>" + pt(0, 0).encode() + b"</trkseg></trk></gpx>"
        self.assertEqual(summarize(data)["tracks"][0]["name"], "")


class ParameterTests(unittest.TestCase):
    DATA = gpx([track("t", pt(0, 0) + pt(0, 0.001))])

    def test_negative_values_rejected(self):
        with self.assertRaises(ValueError):
            summarize(self.DATA, max_speed=-1.0)
        with self.assertRaises(ValueError):
            summarize(self.DATA, elevation_threshold=-0.1)
        with self.assertRaises(ValueError):
            summarize(self.DATA, tolerance=-5.0)

    def test_non_finite_values_rejected(self):
        with self.assertRaises(ValueError):
            summarize(self.DATA, max_speed=float("nan"))
        with self.assertRaises(ValueError):
            summarize(self.DATA, tolerance=float("inf"))

    def test_zero_parameters_are_allowed(self):
        report = summarize(self.DATA, 0.0, 0.0, 0.0)
        seg = report["tracks"][0]["segments"][0]
        self.assertEqual(seg["kept"], [0, 1])


class FixtureTests(unittest.TestCase):
    def test_gap_fixture_outcomes(self):
        from pathlib import Path
        data = Path(__file__).parent.parent.joinpath(
            "fixtures/gap.gpx").read_bytes()
        seg = summarize(data)["tracks"][0]["segments"][0]
        self.assertEqual(seg["kept"], [0, 2, 4])
        self.assertEqual(seg["rejected"], [
            {"index": 1, "reason": "speed"},
            {"index": 3, "reason": "time"},
        ])
        self.assertEqual(seg["simplified"], [0, 4])
        self.assertGreater(seg["distance_m"], 0.0)


if __name__ == "__main__":
    unittest.main()
