import struct
import tempfile
import unittest
from pathlib import Path

from cosidx import generate, search

HEAD = struct.Struct("<8sQQ")
ROW = struct.Struct("<IIqQII")
QUERY = struct.Struct("<IIqqQII")
ENTRY = struct.Struct("<IId")
ANY = 2**32 - 1


def binary(magic, layout, records):
    return HEAD.pack(magic, len(records), 10) + b"".join(
        layout.pack(*meta) + b"".join(ENTRY.pack(term, 0, value) for term, value in vector)
        for meta, vector in records
    )


class Search(unittest.TestCase):
    def test_simple_and_ties(self):
        with tempfile.TemporaryDirectory(dir=".") as path:
            root = Path(path)
            base, batch = root / "base", root / "query"
            base.write_bytes(binary(b"COSDOC1", ROW, [
                ((1, 0, 20, 1, 1, 0), [(2, 1.0)]),
                ((2, 0, 20, 1, 1, 0), [(2, 2.0)]),
                ((3, 1, 20, 1, 1, 0), [(2, 3.0)]),
            ]))
            batch.write_bytes(binary(b"COSQRY1", QUERY, [
                ((2, 0, 20, 20, 1, 1, 0), [(2, 1.0)]),
                ((2, ANY, 20, 20, 0, 0, 0), []),
            ]))
            self.assertEqual(search(base, None, batch)["results"], [[(1, 1.0), (2, 1.0)], []])

    def test_delete_and_insert(self):
        with tempfile.TemporaryDirectory(dir=".") as path:
            root = Path(path)
            base, log, batch = root / "base", root / "log", root / "query"
            base.write_bytes(binary(b"COSDOC1", ROW, [((1, 0, 10, 0, 1, 0), [(2, 1.0)])]))
            log.write_bytes(binary(b"COSUPD1", ROW, [
                ((1, 0, 0, 0, 0, 1), []), ((5, 1, 11, 0, 1, 0), [(2, 1.0)]),
            ]))
            batch.write_bytes(binary(b"COSQRY1", QUERY, [
                ((2, ANY, 0, 30, 0, 1, 0), [(2, 1.0)]),
            ]))
            result = search(base, log, batch)
            self.assertEqual(result["results"], [[(5, 1.0)]])
            self.assertEqual(result["active"], 1)

    def test_generation_and_validation(self):
        with tempfile.TemporaryDirectory(dir=".") as path:
            base, log, batch = generate(path, 38, 30, 7, 9, 3, 9)
            result = search(base, log, batch)
            self.assertEqual(result["queries"], 9)
            self.assertGreater(result["returned"], 0)
            with batch.open("ab") as file:
                file.write(b"x")
            with self.assertRaises(ValueError):
                search(base, log, batch)
    def test_filters_ties_and_empty_results(self):
        with tempfile.TemporaryDirectory(dir=".") as path:
            root = Path(path)
            base, batch = root / "base", root / "query"
            base.write_bytes(binary(b"COSDOC1", ROW, [
                ((1, 0, 10, 0b001, 1, 0), [(1, 1.0)]),
                ((2, 1, 20, 0b010, 1, 0), [(1, 1.0)]),
                ((3, 0, 30, 0b011, 1, 0), [(1, 1.0)]),
                ((4, 0, 30, 0b101, 1, 0), [(9, 1.0)]),
            ]))
            batch.write_bytes(binary(b"COSQRY1", QUERY, [
                ((10, 0, 15, 35, 0b010, 1, 0), [(1, 1.0)]),
                ((10, ANY, 0, 100, 0, 1, 0), [(8, 1.0)]),
                ((0, ANY, 0, 100, 0, 1, 0), [(1, 1.0)]),
            ]))
            self.assertEqual(search(base, None, batch)["results"],
                             [[(3, 1.0)], [(1, 0.0), (2, 0.0), (3, 0.0), (4, 0.0)], []])

    def test_overwrite_uses_replacement_norm(self):
        with tempfile.TemporaryDirectory(dir=".") as path:
            root = Path(path)
            base, log, batch = root / "base", root / "log", root / "query"
            base.write_bytes(binary(b"COSDOC1", ROW, [
                ((7, 0, 10, 0, 1, 0), [(1, 10.0)]),
            ]))
            log.write_bytes(binary(b"COSUPD1", ROW, [
                ((7, 0, 10, 0, 1, 0), [(1, 1.0)]),
            ]))
            batch.write_bytes(binary(b"COSQRY1", QUERY, [
                ((1, ANY, 0, 20, 0, 1, 0), [(1, 1.0)]),
            ]))
            self.assertEqual(search(base, log, batch)["results"], [[(7, 1.0)]])

    def test_extreme_scales_remain_finite(self):
        huge = 1.7e308
        tiny = 5e-324
        with tempfile.TemporaryDirectory(dir=".") as path:
            root = Path(path)
            base, batch = root / "base", root / "query"
            base.write_bytes(binary(b"COSDOC1", ROW, [
                ((1, 0, 1, 0, 2, 0), [(1, huge), (2, huge)]),
                ((2, 0, 1, 0, 2, 0), [(1, tiny), (2, tiny)]),
            ]))
            batch.write_bytes(binary(b"COSQRY1", QUERY, [
                ((10, ANY, 0, 2, 0, 2, 0), [(1, huge), (2, huge)]),
                ((10, ANY, 0, 2, 0, 2, 0), [(1, tiny), (2, tiny)]),
            ]))
            rows = search(base, None, batch)["results"]
            self.assertEqual(len(rows[0]), 2)
            self.assertEqual(len(rows[1]), 2)
            self.assertTrue(all(abs(score) <= 1.0 for row in rows for _, score in row))


if __name__ == "__main__":
    unittest.main()
