import io
import json
import os
import unittest
from contextlib import redirect_stdout

import mspinfo
from tests._helpers import make_v1, make_v2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE_V1 = os.path.join(ROOT, "examples", "icon_v1.msp")
EXAMPLE_V2 = os.path.join(ROOT, "examples", "banner_v2.msp")


class CliTests(unittest.TestCase):
    def _run(self, paths):
        buf = io.StringIO()
        with redirect_stdout(buf):
            mspinfo.main(paths)
        return json.loads(buf.getvalue())

    def test_shipped_examples_summarised(self):
        rows = self._run([EXAMPLE_V1, EXAMPLE_V2])
        self.assertEqual(len(rows), 2)
        v1, v2 = rows
        self.assertNotIn("error", v1)
        self.assertNotIn("error", v2)
        self.assertEqual(v1["version"], 1)
        self.assertEqual(v2["version"], 2)
        for row in rows:
            self.assertEqual(
                set(row),
                {"file", "version", "width", "height", "aspect",
                 "white", "picture_crc32"},
            )
            self.assertRegex(row["picture_crc32"], r"^[0-9a-f]{8}$")

    def test_missing_file_becomes_error_entry(self):
        rows = self._run([os.path.join(ROOT, "does_not_exist.msp")])
        self.assertEqual(len(rows), 1)
        self.assertIn("error", rows[0])

    def test_corrupt_file_becomes_error_entry(self):
        tmp = os.path.join(os.path.dirname(__file__), "_tmp_corrupt.msp")
        try:
            with open(tmp, "wb") as fh:
                fh.write(make_v1(8, 1, [0xFF], checksum=0x0000))
            rows = self._run([tmp])
            self.assertIn("error", rows[0])
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def test_mixed_good_and_bad_inputs(self):
        tmp = os.path.join(os.path.dirname(__file__), "_tmp_bad.msp")
        try:
            with open(tmp, "wb") as fh:
                fh.write(b"BM" + b"\x00" * 40)
            rows = self._run([EXAMPLE_V2, tmp])
            self.assertNotIn("error", rows[0])
            self.assertIn("error", rows[1])
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def test_valid_v2_round_trips_through_cli(self):
        tmp = os.path.join(os.path.dirname(__file__), "_tmp_v2.msp")
        try:
            with open(tmp, "wb") as fh:
                fh.write(make_v2(16, 1, [bytes([0x01, 0xAA, 0xBB])]))
            rows = self._run([tmp])
            self.assertNotIn("error", rows[0])
            self.assertEqual(rows[0]["version"], 2)
            self.assertEqual(rows[0]["width"], 16)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


if __name__ == "__main__":
    unittest.main()
