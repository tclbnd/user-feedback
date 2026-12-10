import math
import os
import struct
import tempfile
import unittest

from array import array

from rankcorr import audit, audit_file

TMP = "/private/tmp/zq-single-pilot-oo26mm52/N188/tmp"
os.makedirs(TMP, exist_ok=True)


def write_bin(rows, layout=0, n=None, tail=b"", magic=b"RKCR01\0\0",
              truncate=None, raw_records=None):
    fd, path = tempfile.mkstemp(dir=TMP, suffix=".bin")
    with os.fdopen(fd, "wb") as f:
        nrows = len(rows) if n is None else n
        f.write(struct.pack("<8sQQ", magic, nrows, layout))
        if raw_records is not None:
            f.write(raw_records)
        else:
            for row in rows:
                if layout == 0:
                    f.write(struct.pack("<ddd", row[0], row[1], row[2]))
                else:
                    f.write(struct.pack("<ddQ", row[0], row[1], int(row[2])))
        f.write(tail)
        if truncate is not None:
            f.truncate(truncate)
    return path


GOOD = [(1.0, 1.0, 1.0), (2.0, 3.0, 2.0), (3.0, 2.0, 0.5)]


class FlatValidation(unittest.TestCase):
    def test_empty(self):
        with self.assertRaises(ValueError):
            audit([])

    def test_bad_length(self):
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 1.0, 4.0])

    def test_nan_inf(self):
        for bad in (math.nan, math.inf, -math.inf):
            with self.assertRaises(ValueError):
                audit([1.0, 2.0, 1.0, 3.0, bad, 1.0])
            with self.assertRaises(ValueError):
                audit([bad, 2.0, 1.0, 3.0, 4.0, 1.0])
            with self.assertRaises(ValueError):
                audit([1.0, 2.0, 1.0, 3.0, 4.0, bad])

    def test_negative_weight(self):
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, -1.0])
        # a genuinely negative weight is rejected even on a second row
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 1.0, 3.0, 4.0, -1e-300])
        # signed zero weights are legal and simply filtered out
        rep = audit([1.0, 2.0, 1.0, 3.0, 4.0, -0.0])
        self.assertEqual(rep["positive"], 1)

    def test_all_zero_weights(self):
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 0.0, 3.0, 4.0, -0.0])

    def test_type_rejections(self):
        with self.assertRaises(ValueError):
            audit([(1, 2, 1), (2, 3, 1)])
        with self.assertRaises(ValueError):
            audit("abc")
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, "1.0"])
        with self.assertRaises(ValueError):
            audit([True, 2.0, 1.0])

    def test_shard_validation(self):
        rows = [v for r in GOOD for v in r]
        for bad in (0, -1, -2 ** 80, "4096", 1.5, True, False, None):
            with self.assertRaises(ValueError, msg=bad):
                audit(rows, shard_rows=bad)
        # oversized shard clamps rather than rejects
        rep = audit(rows, shard_rows=2 ** 80)
        self.assertTrue(rep["ok"])

    def test_array_typecode(self):
        with self.assertRaises(ValueError):
            audit(array("i", [1, 2, 1]))
        rep = audit(array("d", [v for r in GOOD for v in r]))
        self.assertTrue(rep["ok"])

    def test_weight_overflow_rejected(self):
        with self.assertRaises(ValueError):
            audit([1.0, 1.0, 1e308, 2.0, 2.0, 1e308])

    def test_neg_zero_is_valid_zero(self):
        rep = audit([-0.0, -0.0, 1.0, 0.0, 0.0, -0.0])
        self.assertEqual(rep["positive"], 1)


class FileValidation(unittest.TestCase):
    def test_missing_file(self):
        with self.assertRaises(OSError):
            audit_file(os.path.join(TMP, "definitely-not-here.bin"))

    def test_bad_magic(self):
        p = write_bin(GOOD, magic=b"XXXXXXXX")
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_truncated_header(self):
        fd, p = tempfile.mkstemp(dir=TMP, suffix=".bin")
        os.write(fd, b"RKCR01\0\0" + b"\x01" * 7)
        os.close(fd)
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_trailing_bytes(self):
        p = write_bin(GOOD, tail=b"\x00")
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_truncated_record(self):
        full = 24 + 24 * len(GOOD)
        p = write_bin(GOOD, truncate=full - 5)
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_header_count_mismatch(self):
        p = write_bin(GOOD, n=len(GOOD) + 1)
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_bad_layout(self):
        p = write_bin(GOOD, layout=7)
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_layout1_count_too_large(self):
        p = write_bin([(1.0, 1.0, 2 ** 53 + 1), (2.0, 2.0, 1)], layout=1)
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_layout1_huge_uint64_count(self):
        p = write_bin([(1.0, 1.0, 2 ** 64 - 1)], layout=1)
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_layout0_nonfinite_and_negative(self):
        bads = [
            [(math.nan, 1.0, 1.0)],
            [(1.0, math.inf, 1.0)],
            [(1.0, 1.0, -math.inf)],
            [(1.0, 1.0, -0.5)],
        ]
        for extra in bads:
            p = write_bin(GOOD + extra)
            try:
                with self.assertRaises(ValueError):
                    audit_file(p)
            finally:
                os.unlink(p)

    def test_zero_weight_row_still_validated(self):
        p = write_bin(GOOD + [(math.nan, 1.0, 0.0)])
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_empty_body_rejected(self):
        p = write_bin([], n=0)
        try:
            with self.assertRaises(ValueError):
                audit_file(p)
        finally:
            os.unlink(p)

    def test_cli_failure_shape(self):
        import json
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "-B", "rankcorr.py", "audit",
             os.path.join(TMP, "nope.bin")],
            capture_output=True, text=True, cwd=os.getcwd(),
        )
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("error", payload)

