import struct
import tempfile
import unittest
from pathlib import Path

from cosidx import search

HEAD = struct.Struct("<8sQQ")
ROW = struct.Struct("<IIqQII")
QUERY = struct.Struct("<IIqqQII")
ENTRY = struct.Struct("<IId")


def binary(magic, layout, records, vocab=10):
    return HEAD.pack(magic, len(records), vocab) + b"".join(
        layout.pack(*meta) + b"".join(ENTRY.pack(t, 0, v) for t, v in vec)
        for meta, vec in records)


class Validation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=".")
        self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def _base(self):
        p = self.root / "base"
        p.write_bytes(binary(b"COSDOC1", ROW, [
            ((1, 0, 0, 0, 1, 0), [(1, 1.0)]),
        ]))
        return p

    def _query(self, records, vocab=10, magic=b"COSQRY1"):
        p = self.root / "q"
        p.write_bytes(binary(magic, QUERY, records, vocab))
        return p

    def test_bad_magic_rejected(self):
        base = self._base()
        q = self._query([((1, 0, 0, 0, 0, 1, 0), [(1, 1.0)])], magic=b"BOGUS1\0\0")
        with self.assertRaisesRegex(ValueError, "ERR_FORMAT"):
            search(base, None, q)

    def test_vocab_mismatch_rejected(self):
        base = self._base()
        q = self._query([((1, 0, 0, 0, 0, 1, 0), [(1, 1.0)])], vocab=11)
        with self.assertRaisesRegex(ValueError, "ERR_FORMAT"):
            search(base, None, q)

    def test_trailing_bytes_rejected(self):
        base = self._base()
        q = self._query([((1, 0, 0, 0, 0, 1, 0), [(1, 1.0)])])
        with q.open("ab") as f:
            f.write(b"\x01")
        with self.assertRaisesRegex(ValueError, "ERR_FORMAT"):
            search(base, None, q)

    def test_unsorted_corpus_ids_rejected(self):
        p = self.root / "bad"
        p.write_bytes(binary(b"COSDOC1", ROW, [
            ((2, 0, 0, 0, 1, 0), [(1, 1.0)]),
            ((1, 0, 0, 0, 1, 0), [(1, 1.0)]),
        ]))
        q = self._query([((1, 0, 0, 0, 0, 1, 0), [(1, 1.0)])])
        with self.assertRaisesRegex(ValueError, "ERR_FORMAT"):
            search(p, None, q)

    def test_non_monotonic_terms_rejected(self):
        p = self.root / "badq"
        p.write_bytes(binary(b"COSQRY1", QUERY, [
            ((1, 0, 0, 0, 0, 2, 0), [(3, 1.0), (2, 1.0)]),
        ]))
        with self.assertRaisesRegex(ValueError, "ERR_FORMAT"):
            search(self._base(), None, p)


if __name__ == "__main__":
    unittest.main()

