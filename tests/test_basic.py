import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "tsgorilla"


def run(db, ops, ok=True):
    with tempfile.TemporaryDirectory() as temp:
        script = Path(temp) / "ops"
        script.write_text(ops)
        proc = subprocess.run([BIN, "script", db, script], capture_output=True, text=True, timeout=30)
    if ok:
        assert proc.returncode == 0, proc.stderr
    return proc


def lines(proc):
    return [json.loads(line) for line in proc.stdout.splitlines()]


class Basic(unittest.TestCase):
    def test_increasing_points_survive_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db, ops = root / "db", root / "ops"
            ops.write_text("APPEND inlet 10 1.5\nAPPEND inlet 20 2.25\nAPPEND inlet 30 4\nFLUSH\n")
            subprocess.run([BIN, "script", db, ops], check=True, timeout=10)
            ops.write_text("QUERY inlet 10 30\nQUERY unused 0 100\n")
            result = subprocess.run([BIN, "script", db, ops], check=True, capture_output=True, text=True, timeout=10)
            found, empty = map(json.loads, result.stdout.splitlines())
        self.assertEqual(found["count"], 2)
        self.assertEqual(found["points"], [[10, 1.5], [20, 2.25]])
        self.assertEqual(empty["points"], [])


class Spec(unittest.TestCase):
    def test_out_of_order_and_last_write_wins(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            proc = run(db, "APPEND s 30 3\nAPPEND s 10 1\nAPPEND s 20 2\nAPPEND s 20 2.5\n"
                           "FLUSH\nAPPEND s 15 1.5\nAPPEND s 10 9\nQUERY s 0 *\n")
            (query,) = lines(proc)
        self.assertEqual(query["points"], [[10, 9], [15, 1.5], [20, 2.5], [30, 3]])

    def test_compact_keeps_queries_byte_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            run(db, "APPEND s 1 1\nAPPEND s 2 2\nFLUSH\nAPPEND s 2 22\nAPPEND s 3 3\nFLUSH\n")
            before = run(db, "QUERY s 0 *\nSTATS\n").stdout
            run(db, "COMPACT\n")
            after_query, after_stats = run(db, "QUERY s 0 *\nSTATS\n").stdout.splitlines()
            stats_before = json.loads(before.splitlines()[1])
            stats_after = json.loads(after_stats)
        self.assertEqual(before.splitlines()[0], after_query)
        self.assertLessEqual(stats_after["disk_bytes"], stats_before["disk_bytes"])
        self.assertEqual(stats_after["total_points"], 3)
        self.assertEqual(stats_after["raw_bytes"], 48)
        self.assertEqual(stats_after["series_count"], 1)

    def test_signed_zero_and_tiny_values_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            run(db, "APPEND z 1 -0.0\nAPPEND z 2 0.0\nAPPEND z 3 5e-324\nAPPEND z 4 0x1.8p1\nFLUSH\n")
            raw = run(db, "QUERY z 0 *\n").stdout
            (query,) = lines(type("P", (), {"stdout": raw}))
        compact = raw.replace(" ", "")
        self.assertIn('"points":[[1,-0.0],[2,0],[3,4.9406564584124654e-324],[4,3]]', compact)
        self.assertEqual(query["points"][2][1], 5e-324)
        self.assertEqual(query["points"][3][1], 3.0)

    def test_crash_truncate_keeps_durable_prefix(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            run(db, "APPEND a 1 1\nAPPEND a 2 2\nFLUSH\nAPPEND a 3 3\nAPPEND a 4 4\nFLUSH\n")
            run(db, "CRASH_TRUNC_TAIL 10\n")
            after = run(db, "QUERY a 0 *\n").stdout
            again = run(db, "QUERY a 0 *\n").stdout
            (query,) = lines(type("P", (), {"stdout": after}))
        self.assertEqual(query["points"], [[1, 1], [2, 2]])
        self.assertEqual(after, again)

    def test_crash_corrupt_drops_only_last_chunk(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            run(db, "APPEND a 1 1\nAPPEND a 2 2\nFLUSH\nAPPEND a 3 3\nFLUSH\n")
            run(db, "CRASH_CORRUPT_LAST_CHUNK\n")
            first = run(db, "QUERY a 0 *\n").stdout
            second = run(db, "QUERY a 0 *\n").stdout
            (query,) = lines(type("P", (), {"stdout": first}))
            run(db, "CRASH_TRUNC_TAIL 999999\nCRASH_CORRUPT_LAST_CHUNK\nCRASH_CORRUPT_LAST_CHUNK\n")
            (stats,) = lines(run(db, "STATS\n"))
        self.assertEqual(query["points"], [[1, 1], [2, 2]])
        self.assertEqual(first, second)
        self.assertEqual(stats["total_points"], 0)
        self.assertEqual(stats["disk_bytes"], 0)
        self.assertEqual(stats["bits_per_sample"], 0)

    def test_snapshot_isolated_from_writes_flush_compact(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            proc = run(db, "APPEND s 1 1\nAPPEND s 2 2\nSNAP_OPEN v1\nAPPEND s 3 3\nAPPEND s 1 99\n"
                           "FLUSH\nCOMPACT\nSNAP_DOWNSAMPLE v1 s 0 100 10\nDOWNSAMPLE s 0 100 10\n")
            snap, live = lines(proc)
            db2 = Path(temp) / "db2"
            proc = run(db2, "APPEND s 5 42\nSNAP_OPEN v\nSNAP_DOWNSAMPLE v s 0 10 1\n")
            (unflushed,) = lines(proc)
            bad = run(db, "SNAP_DOWNSAMPLE nope s 0 10 1\n", ok=False)
        self.assertEqual(snap["op"], "snap_downsample")
        self.assertEqual(snap["snap"], "v1")
        self.assertEqual(snap["buckets"][0]["count"], 2)
        self.assertEqual(snap["buckets"][0]["sum"], 3.0)
        self.assertEqual(live["buckets"][0]["count"], 3)
        self.assertEqual(live["buckets"][0]["sum"], 104.0)
        self.assertEqual(unflushed["buckets"][0]["sum"], 42.0)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("line 1", bad.stderr)

    def test_downsample_negative_and_wide_ranges(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            run(db, "APPEND n -100 1\nAPPEND n -1 2\nAPPEND n 0 4\nAPPEND n 99 8\nAPPEND n 100 16\nFLUSH\n")
            (neg,) = lines(run(db, "DOWNSAMPLE n -100 100 100\n"))
            (wide,) = lines(run(db, "DOWNSAMPLE n 0 * 1000000000000\n"))
        got = [(b["bucket_start"], b["count"], b["sum"]) for b in neg["buckets"]]
        self.assertEqual(got, [(-100, 2, 3.0), (0, 2, 12.0)])
        self.assertEqual(len(wide["buckets"]), 1)
        self.assertEqual(wide["buckets"][0]["count"], 3)
        self.assertEqual(wide["buckets"][0]["bucket_start"], 0)

    def test_signed_zero_extremes_and_neumaier(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            run(db, "APPEND m 1 0.0\nAPPEND m 2 -0.0\nAPPEND m 3 1e300\nAPPEND m 4 -1e300\n"
                    "APPEND m 5 1\nAPPEND m 6 1e-300\nFLUSH\n")
            raw = run(db, "DOWNSAMPLE m 1 3 10\nDOWNSAMPLE m 3 7 10\n").stdout
            _, wide = lines(type("P", (), {"stdout": raw}))
        self.assertIn('"min":-0.0', raw)
        self.assertIn('"max":0,', raw)
        bucket = wide["buckets"][0]
        self.assertEqual(bucket["count"], 4)
        self.assertEqual(bucket["sum"], 1.0)
        self.assertEqual(bucket["avg"], 0.25)

    def test_overflow_aggregates_are_null(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            run(db, "APPEND o 1 1.7976931348623157e308\nAPPEND o 2 1.7976931348623157e308\nFLUSH\n")
            raw = run(db, "DOWNSAMPLE o 0 10 10\n").stdout
        self.assertIn('"sum":null', raw)
        self.assertIn('"avg":null', raw)

    def test_invalid_values_report_line(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            nan = run(db, "APPEND s 1 nan\n", ok=False)
            inf = run(db, "APPEND s 1 1\nAPPEND s 2 inf\n", ok=False)
            ok = run(db, "APPEND s 1 0x1p-2\nQUERY s 0 10\n")
            (query,) = lines(ok)
        self.assertNotEqual(nan.returncode, 0)
        self.assertIn("line 1", nan.stderr)
        self.assertNotEqual(inf.returncode, 0)
        self.assertIn("line 2", inf.stderr)
        self.assertEqual(query["points"], [[1, 0.25]])

    def test_backfill_across_flush_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "db"
            ops = ["APPEND b %d %d.5" % (i, i) for i in range(9000) if i % 10]
            ops.append("FLUSH")
            ops += ["APPEND b %d %d.5" % (i, i) for i in range(9000) if not i % 10]
            ops.append("FLUSH")
            ops.append("QUERY b 0 *")
            first = run(db, "\n".join(ops) + "\n").stdout
            second = run(db, "QUERY b 0 *\n").stdout
            (query,) = lines(type("P", (), {"stdout": first}))
        self.assertEqual(query["count"], 9000)
        self.assertTrue(all(pt == [i, i + 0.5] for i, pt in enumerate(query["points"])))
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
