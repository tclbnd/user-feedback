import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import wpkbuild as W

ROOT = Path(__file__).resolve().parent.parent
BIN = os.environ.get("WALPACK_BIN", str(ROOT / "walpack"))


def make_big(nseg=64, recs=256, val=2048, codec=1):
    segs = []
    lsn = 1
    for s in range(nseg):
        recs_ = []
        for r in range(recs):
            delta = 0 if r == 0 else 1
            recs_.append(W.Rec(delta, 1, "key%04d" % r, bytes([r & 0xFF]) * val))
            lsn += delta
        segs.append(W.Segment(s, recs_, lsn - (recs - 1), codec=codec))
        lsn += 1
    return W.Archive(segs, flags=1 if codec else 0)


class BigFileTests(unittest.TestCase):
    def test_large_archive_decodes_accurately_and_streams(self):
        a = make_big()
        data = a.build()
        self.assertGreaterEqual(len(data), 32 * 1048576)
        path = os.path.join(os.environ["TMPDIR"], "wpk_big_%d.wpk" % os.getpid())
        with open(path, "wb") as f:
            f.write(data)
        try:
            r = subprocess.run([BIN, "decode", path], capture_output=True, text=True)
        finally:
            os.remove(path)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertEqual(d["segments"], 64)
        self.assertEqual(d["records"], 64 * 256)
        self.assertEqual(d["total_bytes"], 64 * 256 * (7 + 2048))
        self.assertEqual(d["last_lsn"], 64 * 256)


if __name__ == "__main__":
    unittest.main()
