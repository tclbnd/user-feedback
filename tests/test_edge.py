import math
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
INF = math.inf


def binary(magic, layout, records, vocab=10):
    return HEAD.pack(magic, len(records), vocab) + b"".join(
        layout.pack(*meta) + b"".join(ENTRY.pack(t, 0, v) for t, v in vec)
        for meta, vec in records)


class EdgeCases(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=".")
        self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, name, magic, layout, records, vocab=10):
        path = self.root / name
        path.write_bytes(binary(magic, layout, records, vocab))
        return path

    def test_extreme_scale_units_still_ranked(self):
        # Huge and tiny but finite components must not collapse to NaN/blank.
        huge = 1e200
        tiny = 1e-200
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 0, 10, 1, 2, 0), [(1, huge), (2, huge)]),
            ((2, 0, 10, 1, 2, 0), [(1, tiny), (2, tiny)]),
            ((3, 0, 10, 1, 1, 0), [(1, 1.0)]),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            ((3, 0, 0, 100, 1, 2, 0), [(1, huge), (2, huge)]),
            ((3, 0, 0, 100, 1, 2, 0), [(1, tiny), (2, tiny)]),
        ])
        rows = search(base, None, q)["results"]
        for row in rows:
            self.assertTrue(row, "extreme scale must never produce a blank list")
            for _, score in row:
                self.assertTrue(math.isfinite(score))
                self.assertLessEqual(abs(score), 1.0 + 1e-12)
        # Both scaled versions of the same description rank doc 1 first (cos=1).
        self.assertEqual(rows[0][0][0], 1)
        self.assertEqual(rows[1][0][0], 1)
        self.assertAlmostEqual(rows[0][0][1], 1.0, places=12)

    def test_subnormal_and_negative_components(self):
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 0, 0, 0, 2, 0), [(0, 5e-324), (1, -2.0)]),
            ((2, 0, 0, 0, 1, 0), [(1, 2.0)]),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            ((2, 0, -1, 1, 0, 1, 0), [(1, 1.0)]),
        ])
        row = search(base, None, q)["results"][0]
        # doc 2 is a perfect +1 match; doc 1 is a negative match, ranked after.
        self.assertEqual([doc for doc, _ in row], [2, 1])
        self.assertAlmostEqual(row[0][1], 1.0)
        self.assertLess(row[1][1], 0.0)

    def test_ties_break_by_doc_id_deterministically(self):
        docs = [((i, 0, 5, 0, 1, 0), [(3, 1.0)]) for i in range(1, 21)]
        base = self.write("base", b"COSDOC1", ROW, docs)
        q = self.write("q", b"COSQRY1", QUERY, [
            ((20, 0, 0, 10, 0, 1, 0), [(3, 1.0)]),
        ])
        first = search(base, None, q)["results"][0]
        for _ in range(5):  # repeated replay must be byte-identical
            again = search(base, None, q)["results"][0]
            self.assertEqual(first, again)
        self.assertEqual([doc for doc, _ in first], list(range(1, 21)))

    def test_overwrite_refreshes_similarity(self):
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 0, 0, 0, 1, 0), [(1, 1.0)]),
            ((2, 0, 0, 0, 1, 0), [(1, 1.0)]),
        ])
        # Re-send doc 1 with an orthogonal description; old similarity is gone.
        log = self.write("log", b"COSUPD1", ROW, [
            ((1, 0, 0, 0, 1, 0), [(2, 9.0)]),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            ((2, 0, -1, 1, 0, 1, 0), [(1, 1.0)]),
        ])
        row = search(base, log, q)["results"][0]
        self.assertEqual(row[0][0], 2)  # doc 1 no longer matches term 1

    def test_delete_removes_from_candidates_and_filters(self):
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 2, 7, 0b11, 1, 0), [(1, 1.0)]),
            ((2, 2, 7, 0b11, 1, 0), [(1, 1.0)]),
            ((3, 2, 7, 0b11, 1, 0), [(1, 1.0)]),
        ])
        log = self.write("log", b"COSUPD1", ROW, [
            ((2, 0, 0, 0, 0, 1), []),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            ((10, 2, 7, 7, 0b11, 1, 0), [(1, 1.0)]),
        ])
        result = search(base, log, q)
        self.assertEqual([d for d, _ in result["results"][0]], [1, 3])
        self.assertEqual(result["active"], 2)

    def test_filter_excludes_out_of_range_rows(self):
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 3, 100, 0b001, 1, 0), [(1, 1.0)]),
            ((2, 3, 200, 0b010, 1, 0), [(1, 1.0)]),
            ((3, 3, 150, 0b011, 1, 0), [(1, 1.0)]),
            ((4, 4, 150, 0b011, 1, 0), [(1, 1.0)]),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            # tenant 3, window [120,160], must contain tag bit 0b010
            ((10, 3, 120, 160, 0b010, 1, 0), [(1, 1.0)]),
        ])
        self.assertEqual([d for d, _ in search(base, None, q)["results"][0]], [3])

    def test_consistent_empty_results(self):
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 0, 0, 0, 1, 0), [(1, 1.0)]),
            ((2, 0, 0, 0, 0, 0), []),  # zero-vector document stays invisible
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            ((10, 0, 0, 0, 0, 0, 0), []),          # zero-vector query
            ((0, 0, 0, 0, 0, 1, 0), [(1, 1.0)]),   # zero limit
            ((10, 0, 500, 900, 0, 1, 0), [(1, 1.0)]),  # everything filtered
        ])
        result = search(base, None, q)
        self.assertEqual(result["results"], [[], [], []])
        self.assertEqual(result["returned"], 0)

    def test_zero_score_overlap_still_ranked(self):
        # A query term absent from the corpus yields zero cosine scores, but per
        # the spec those rows still participate and are ranked by document id.
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 0, 0, 0, 1, 0), [(1, 1.0)]),
            ((2, 0, 0, 0, 1, 0), [(1, 1.0)]),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            ((10, 0, -1, 1, 0, 1, 0), [(9, 1.0)]),
        ])
        row = search(base, None, q)["results"][0]
        self.assertEqual([d for d, _ in row], [1, 2])
        self.assertTrue(all(s == 0.0 for _, s in row))

    def test_zero_query_batch(self):
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 0, 0, 0, 1, 0), [(1, 1.0)]),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [])
        self.assertEqual(search(base, None, q)["results"], [])

    def test_score_clamped_to_unit_interval(self):
        base = self.write("base", b"COSDOC1", ROW, [
            ((1, 0, 0, 0, 2, 0), [(0, 1.0), (1, 1e-300)]),
        ])
        q = self.write("q", b"COSQRY1", QUERY, [
            ((1, 0, -1, 1, 0, 2, 0), [(0, 1.0), (1, 1.0)]),
        ])
        for _, score in search(base, None, q)["results"][0]:
            self.assertLessEqual(abs(score), 1.0)


class GeneratedRoundTrip(unittest.TestCase):
    def test_generated_dataset_stats_and_rows(self):
        with tempfile.TemporaryDirectory(dir=".") as path:
            base, log, q = generate(path, 500, 120, 80, 30, 7, 52)
            result = search(base, log, q)
            self.assertEqual(result["queries"], 30)
            self.assertEqual(len(result["results"]), 30)
            for row in result["results"]:
                self.assertLessEqual(len(row), 7)
                scores = [s for _, s in row]
                self.assertEqual(scores, sorted(scores, reverse=True))
                # Within any exact-score tie, document ids must be ascending.
                i = 0
                while i < len(row):
                    j = i + 1
                    while j < len(row) and row[j][1] == row[i][1]:
                        j += 1
                    tied = [d for d, _ in row[i:j]]
                    self.assertEqual(tied, sorted(tied))
                    i = j
                for _, s in row:
                    self.assertTrue(math.isfinite(s) and -1.0 <= s <= 1.0)


if __name__ == "__main__":
    unittest.main()

