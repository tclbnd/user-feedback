"""bm25idx 的基础工程测试：索引流格式、BM25 打分与命令行契约。"""
import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORPUS_HEAD = struct.Struct("<8sqqq")
DOC_HEAD = struct.Struct("<IiqIHH")
POSTING = struct.Struct("<IH")
UPDATE_HEAD = struct.Struct("<8sq")
UPDATE_ROW = struct.Struct("<HIiqIHH")
QUERY_HEAD = struct.Struct("<8sq")
QUERY_ROW = struct.Struct("<HHiqqI")
K1 = 1.2
B = 0.75
WIDE = (0, 1 << 40)


def write_corpus(path, vocab, docs):
    body = b""
    postings = 0
    for doc_id, tenant, ts, tags, length, terms in docs:
        body += DOC_HEAD.pack(doc_id, tenant, ts, tags, len(terms), length)
        for term, tf in terms:
            body += POSTING.pack(term, tf)
        postings += len(terms)
    path.write_bytes(CORPUS_HEAD.pack(b"BM25CRP1", len(docs), vocab, postings) + body)
    return path


def write_updates(path, rows):
    body = b""
    for row in rows:
        if row[0] == 1:
            body += UPDATE_ROW.pack(1, row[1], 0, 0, 0, 0, 0)
            continue
        _, doc_id, tenant, ts, tags, length, terms = row
        body += UPDATE_ROW.pack(2, doc_id, tenant, ts, tags, len(terms), length)
        for term, tf in terms:
            body += POSTING.pack(term, tf)
    path.write_bytes(UPDATE_HEAD.pack(b"BM25UPD1", len(rows)) + body)
    return path


def write_queries(path, queries):
    body = b""
    for terms, top_k, tenant, window, tags in queries:
        body += QUERY_ROW.pack(len(terms), top_k, tenant, window[0], window[1], tags)
        for term in terms:
            body += struct.pack("<I", term)
    path.write_bytes(QUERY_HEAD.pack(b"BM25QRY1", len(queries)) + body)
    return path


def term_weight(idf, tf, length, avgdl):
    return idf * (tf * (K1 + 1.0)) / (tf + K1 * (1.0 - B + B * length / avgdl))


def idf(active, df):
    return math.log(1.0 + (active - df + 0.5) / (df + 0.5))


class Harness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp_root = ROOT / ".tmp" / "py-basic"
        tmp_root.mkdir(parents=True, exist_ok=True)
        cls.store = tempfile.TemporaryDirectory(prefix="run-", dir=tmp_root)
        cls.folder = Path(cls.store.name)

    @classmethod
    def tearDownClass(cls):
        cls.store.cleanup()

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", "bm25idx.py", *[str(a) for a in args]],
                              cwd=ROOT, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def search(self, corpus, queries, updates=None, code=0):
        args = ["search", "--corpus", corpus, "--queries", queries]
        if updates is not None:
            args += ["--updates", updates]
        return self.cli(*args, code=code)


class TestIndexStream(Harness):
    def test_generated_files_are_reproducible(self):
        first = self.cli("gen", "--out", self.folder / "a", "--docs", 300, "--vocab", 200,
                         "--updates", 40, "--queries", 16, "--seed", 5)
        self.cli("gen", "--out", self.folder / "b", "--docs", 300, "--vocab", 200,
                 "--updates", 40, "--queries", 16, "--seed", 5)
        self.assertTrue(first["ok"])
        for name in ("corpus.bin", "updates.bin", "queries.bin"):
            self.assertEqual((self.folder / "a" / name).read_bytes(),
                             (self.folder / "b" / name).read_bytes(), name)

    def test_single_term_score_follows_definition(self):
        docs = [(1, 0, 100, 1, 10, [(0, 3)]), (2, 0, 100, 1, 20, [(0, 1), (1, 2)])]
        corpus = write_corpus(self.folder / "one.bin", 4, docs)
        queries = write_queries(self.folder / "one_q.bin", [([0], 5, -1, WIDE, 0)])
        result = self.search(corpus, queries)
        avgdl = 15.0
        expected = [term_weight(idf(2, 2), 3, 10, avgdl), term_weight(idf(2, 2), 1, 20, avgdl)]
        self.assertEqual([hit["doc_id"] for hit in result["results"][0]], [1, 2])
        for hit, value in zip(result["results"][0], expected):
            self.assertAlmostEqual(hit["score"], value, delta=1e-12)

    def test_ranking_is_descending_and_truncated(self):
        docs = [(i + 1, 0, 100 + i, 1, 8 + i, [(0, 4 - (i % 3)), (1, 1 + i % 2)])
                for i in range(12)]
        corpus = write_corpus(self.folder / "rank.bin", 8, docs)
        queries = write_queries(self.folder / "rank_q.bin", [([0, 1], 4, -1, WIDE, 0)])
        hits = self.search(corpus, queries)["results"][0]
        self.assertEqual(len(hits), 4)
        self.assertEqual([hit["score"] for hit in hits],
                         sorted((hit["score"] for hit in hits), reverse=True))

    def test_tenant_filter_selects_one_tenant(self):
        docs = [(i + 1, i % 3, 500, 7, 12, [(2, 2)]) for i in range(9)]
        corpus = write_corpus(self.folder / "tenant.bin", 5, docs)
        queries = write_queries(self.folder / "tenant_q.bin", [([2], 20, 1, WIDE, 0)])
        hits = self.search(corpus, queries)["results"][0]
        self.assertEqual(sorted(hit["doc_id"] for hit in hits), [2, 5, 8])

    def test_unused_term_returns_no_hits(self):
        docs = [(1, 0, 10, 3, 6, [(1, 2)]), (2, 0, 20, 3, 9, [(1, 1)])]
        corpus = write_corpus(self.folder / "miss.bin", 6, docs)
        queries = write_queries(self.folder / "miss_q.bin", [([4], 5, -1, WIDE, 0)])
        result = self.search(corpus, queries)
        self.assertEqual(result["results"], [[]])
        self.assertEqual(result["docs_total"], 2)

    def test_deleted_document_disappears(self):
        docs = [(i + 1, 0, 300, 1, 10, [(1, 2)]) for i in range(5)]
        corpus = write_corpus(self.folder / "drop.bin", 4, docs)
        updates = write_updates(self.folder / "drop_u.bin", [(1, 2), (1, 4)])
        queries = write_queries(self.folder / "drop_q.bin", [([1], 10, -1, WIDE, 0)])
        hits = self.search(corpus, queries, updates)["results"][0]
        self.assertEqual(sorted(hit["doc_id"] for hit in hits), [1, 3, 5])

    def test_missing_and_damaged_inputs_report_codes(self):
        docs = [(1, 0, 10, 1, 5, [(0, 1)])]
        corpus = write_corpus(self.folder / "valid.bin", 3, docs)
        queries = write_queries(self.folder / "valid_q.bin", [([0], 3, -1, WIDE, 0)])
        absent = self.search(self.folder / "absent.bin", queries, code=1)
        self.assertEqual(absent["error_code"], "ERR_IO")
        broken = self.folder / "broken.bin"
        broken.write_bytes(b"BM25XXX1" + corpus.read_bytes()[8:])
        self.assertEqual(self.search(broken, queries, code=1)["error_code"], "ERR_FORMAT")

    def test_bench_reports_timing_and_footprint(self):
        result = self.cli("bench", "--docs", 4000, "--vocab", 1500, "--updates", 200,
                          "--queries", 32)
        self.assertTrue(result["ok"])
        self.assertGreater(result["seconds"], 0)
        self.assertGreater(result["rss_bytes"], 0)
        self.assertEqual(result["queries"], 32)


if __name__ == "__main__":
    unittest.main()
