"""逐值复算的穷举 BM25 参考实现，与原生引擎在大量随机与边界场景下逐值比对。"""
import functools
import json
import math
import random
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
EPS = 1e-12


def write_corpus(path, vocab, docs):
    body = b""
    postings = 0
    for doc_id, tenant, ts, tags, length, terms in docs:
        body += DOC_HEAD.pack(doc_id, tenant, ts, tags, len(terms), length)
        for term, tf in terms:
            body += POSTING.pack(term, tf)
        postings += len(terms)
    path.write_bytes(CORPUS_HEAD.pack(b"BM25CRP1", len(docs), vocab, postings) + body)


def write_updates(path, rows):
    body = b""
    for row in rows:
        if row[0] == 1:
            body += UPDATE_ROW.pack(1, row[1], 0, 0, 0, 0, 0)
            continue
        op, doc_id, tenant, ts, tags, length, terms = row
        body += UPDATE_ROW.pack(op, doc_id, tenant, ts, tags, len(terms), length)
        for term, tf in terms:
            body += POSTING.pack(term, tf)
    path.write_bytes(UPDATE_HEAD.pack(b"BM25UPD1", len(rows)) + body)

def write_queries(path, queries):
    body = b""
    for terms, top_k, tenant, window, tags in queries:
        body += QUERY_ROW.pack(len(terms), top_k, tenant, window[0], window[1], tags)
        for term in terms:
            body += struct.pack("<I", term)
    path.write_bytes(QUERY_HEAD.pack(b"BM25QRY1", len(queries)) + body)


def idf(active, df):
    if df <= 0 or active <= 0:
        return 0.0
    return math.log(1.0 + (active - df + 0.5) / (df + 0.5))


def exhaustive(docs, vocab, updates, queries):
    """纯 Python 穷举：应用更新后重建全部统计，再逐文档逐词项按定义打分。"""
    table = {}
    for doc_id, tenant, ts, tags, length, terms in docs:
        table[doc_id] = [tenant, ts, tags, length, dict(terms), True]
    if updates:
        for row in updates:
            if row[0] == 1:
                table[row[1]][5] = False
            else:
                _, doc_id, tenant, ts, tags, length, terms = row
                table[doc_id] = [tenant, ts, tags, length, dict(terms), True]
    alive = {i: r for i, r in table.items() if r[5]}
    n = len(alive)
    avgdl = sum(r[3] for r in alive.values()) / n if n else 0.0
    df = {}
    for r in alive.values():
        for t in r[4]:
            df[t] = df.get(t, 0) + 1

    out = []
    for qterms, top_k, tenant, (ts_min, ts_max), tags in queries:
        qtf = {}
        for t in qterms:
            qtf[t] = qtf.get(t, 0) + 1
        scored = []
        for doc_id, r in alive.items():
            d_tenant, d_ts, d_tags, d_len, body, _ = r
            if tenant >= 0 and d_tenant != tenant:
                continue
            if not (ts_min <= d_ts <= ts_max):
                continue
            if tags and (d_tags & tags) != tags:
                continue
            score = 0.0
            matched = False
            for t in sorted(qtf):
                if t not in body:
                    continue
                matched = True
                tf = body[t]
                norm = K1 * (1.0 - B + B * d_len / avgdl)
                w = idf(n, df.get(t, 0)) * (tf * (K1 + 1.0)) / (tf + norm)
                score += qtf[t] * w
            # 求和只累加文档确实包含的词项；一个查询词项都不含的文档不是候选。
            if matched:
                scored.append((doc_id, score))

        def cmp(a, b):
            if a[1] > b[1] + EPS:
                return -1
            if b[1] > a[1] + EPS:
                return 1
            return -1 if a[0] < b[0] else (1 if a[0] > b[0] else 0)

        if top_k <= 0 or not qterms or ts_min > ts_max:
            out.append([])
            continue
        ordered = sorted(scored, key=functools.cmp_to_key(cmp))
        out.append(ordered[:top_k])
    return out, n, sum(len(r[4]) for r in alive.values()), avgdl


class OracleCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp_root = ROOT / ".tmp" / "py-oracle"
        tmp_root.mkdir(parents=True, exist_ok=True)
        cls.store = tempfile.TemporaryDirectory(prefix="run-", dir=tmp_root)
        cls.folder = Path(cls.store.name)

    @classmethod
    def tearDownClass(cls):
        cls.store.cleanup()

    def cli_search(self, corpus, queries, updates=None):
        args = [sys.executable, "-B", "bm25idx.py", "search", "--corpus", str(corpus),
                "--queries", str(queries)]
        if updates is not None:
            args += ["--updates", str(updates)]
        proc = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def assert_matches(self, docs, vocab, updates, queries):
        corpus = self.folder / "c.bin"
        ups = self.folder / "u.bin"
        qf = self.folder / "q.bin"
        write_corpus(corpus, vocab, docs)
        write_updates(ups, updates or [])
        write_queries(qf, queries)
        want, n, postings, avgdl = exhaustive(docs, vocab, updates, queries)
        got = self.cli_search(corpus, qf, ups if updates else None)
        self.assertEqual(got["docs_active"], n)
        self.assertEqual(got["postings"], postings)
        if n:
            self.assertAlmostEqual(got["avgdl"], avgdl, delta=1e-12)
        self.assertEqual(len(got["results"]), len(queries))
        for i, (exp, hits) in enumerate(zip(want, got["results"])):
            self.assertEqual([h["doc_id"] for h in hits], [d for d, _ in exp], f"query {i} ids")
            for h, (_, score) in zip(hits, exp):
                self.assertAlmostEqual(h["score"], score, delta=1e-10, msg=f"query {i} score")

    def test_random_round_trips_with_and_without_updates(self):
        rng = random.Random(1234)
        for trial in range(6):
            vocab = 40
            doc_count = 120
            docs = []
            for i in range(doc_count):
                terms = {}
                for _ in range(rng.randint(1, 8)):
                    t = rng.randrange(vocab)
                    terms[t] = terms.get(t, 0) + rng.randint(1, 3)
                body = sorted(terms.items())
                length = max(sum(tf for _, tf in body), 1) + rng.randint(0, 6)
                docs.append((i + 1, rng.randrange(5), rng.randrange(1000),
                             rng.randrange(1, 256), length, body))
            updates = []
            for _ in range(rng.randint(0, 60)):
                doc_id = rng.randrange(1, doc_count + 1)
                if rng.random() < 0.4:
                    updates.append((1, doc_id))
                else:
                    terms = {}
                    for _ in range(rng.randint(1, 6)):
                        t = rng.randrange(vocab)
                        terms[t] = terms.get(t, 0) + rng.randint(1, 3)
                    body = sorted(terms.items())
                    length = max(sum(tf for _, tf in body), 1) + rng.randint(0, 4)
                    updates.append((2, doc_id, rng.randrange(5), rng.randrange(1000),
                                    rng.randrange(1, 256), length, body))
            queries = []
            for _ in range(40):
                qterms = [rng.randrange(vocab) for _ in range(rng.randint(1, 9))]
                if rng.random() < 0.3:
                    qterms += rng.sample(qterms, rng.randint(1, len(qterms)))
                lo = rng.randrange(0, 1000)
                hi = lo + rng.randrange(0, 200)
                queries.append((qterms, rng.choice([0, 1, 5, 20]), rng.choice([-1, 0, 1, 2, 4]),
                                (lo, hi), rng.choice([0, 1, 3, 7, 255])))
            self.assert_matches(docs, vocab, updates, queries)
            self.assert_matches(docs, vocab, [], queries)

    def test_exact_ties_ordered_by_doc_id(self):
        docs = [(i, 0, 100, 0, 4, [(5, 1)]) for i in range(1, 31)]
        queries = [([5], 12, -1, (0, 1000), 0)]
        self.assert_matches(docs, 8, [], queries)
        got = self.cli_search(self.folder / "c.bin", self.folder / "q.bin")
        self.assertEqual([h["doc_id"] for h in got["results"][0]], list(range(1, 13)))

    def test_closed_timestamp_interval_keeps_both_bounds(self):
        docs = [(1, 0, 50, 0, 2, [(1, 1)]), (2, 0, 60, 0, 2, [(1, 1)]),
                (3, 0, 70, 0, 2, [(1, 1)])]
        queries = [([1], 10, -1, (60, 60), 0), ([1], 10, -1, (50, 70), 0),
                   ([1], 10, -1, (71, 100), 0)]
        self.assert_matches(docs, 4, [], queries)

    def test_tag_mask_requires_all_bits(self):
        docs = [(1, 0, 10, 0b001, 2, [(1, 1)]), (2, 0, 10, 0b011, 2, [(1, 1)]),
                (3, 0, 10, 0b110, 2, [(1, 1)])]
        queries = [([1], 10, -1, (0, 100), 0b010), ([1], 10, -1, (0, 100), 0b101)]
        self.assert_matches(docs, 4, [], queries)

    def test_duplicate_query_terms_accumulate(self):
        docs = [(1, 0, 10, 0, 5, [(2, 2)]), (2, 0, 10, 0, 5, [(2, 1), (3, 1)])]
        queries = [([2, 2, 2], 10, -1, (0, 100), 0), ([3, 2, 3, 2], 10, -1, (0, 100), 0),
                   ([2, 2], 10, -1, (0, 100), 0)]
        self.assert_matches(docs, 6, [], queries)

    def test_empty_queries_and_zero_topk_return_empty(self):
        docs = [(1, 0, 10, 0, 3, [(1, 1)])]
        # term 3 在 vocab=4 内但未被任何文档使用，验证“词项无命中”返回空列表。
        queries = [([], 10, -1, (0, 100), 0), ([1], 0, -1, (0, 100), 0),
                   ([3], 10, -1, (0, 100), 0), ([1], 10, -1, (50, 60), 0)]
        self.assert_matches(docs, 4, [], queries)

    def test_delete_all_leaves_consistent_empty_index(self):
        docs = [(i, 0, 10, 0, 3, [(i % 5, 1)]) for i in range(1, 21)]
        updates = [(1, i) for i in range(1, 21)]
        queries = [([1], 10, -1, (0, 100), 0), ([], 5, -1, (0, 100), 0)]
        self.assert_matches(docs, 8, updates, queries)

    def test_override_revives_deleted_and_replaces_stats(self):
        docs = [(1, 0, 10, 0, 4, [(1, 2)]), (2, 0, 10, 0, 4, [(1, 1), (2, 1)])]
        updates = [(1, 1), (2, 1, 0, 10, 0, 3, [(3, 3)])]
        queries = [([1], 10, -1, (0, 100), 0), ([3], 10, -1, (0, 100), 0),
                   ([2], 10, -1, (0, 100), 0)]
        self.assert_matches(docs, 6, updates, queries)

    def test_capacity_limits_enforced(self):
        docs = [(1, 0, 10, 0, 2, [(0, 1)])]
        corpus = self.folder / "cap_c.bin"
        write_corpus(corpus, 4, docs)

        def expect_error(queries, code):
            qf = self.folder / "cap_q.bin"
            write_queries(qf, queries)
            proc = subprocess.run([sys.executable, "-B", "bm25idx.py", "search", "--corpus",
                                   str(corpus), "--queries", str(qf)], cwd=ROOT,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stdout)["error_code"], code)

        expect_error([([0], 10, -1, (0, 100), 0)] * 65537, "ERR_QUERY_CAP")
        expect_error([([0] * 65, 10, -1, (0, 100), 0)], "ERR_QUERY_CAP")
        expect_error([([0], 4097, -1, (0, 100), 0)], "ERR_ARGUMENT")
        expect_error([([99], 10, -1, (0, 100), 0)], "ERR_FORMAT")

    def test_large_batch_is_accepted(self):
        docs = [(i + 1, 0, 10, 0, 3, [(i % 12, 1)]) for i in range(200)]
        corpus = self.folder / "big_c.bin"
        write_corpus(corpus, 16, docs)
        queries = [([i % 12], 10, -1, (0, 100), 0) for i in range(2000)]
        qf = self.folder / "big_q.bin"
        write_queries(qf, queries)
        got = self.cli_search(corpus, qf)
        self.assertEqual(got["queries"], 2000)
        self.assertTrue(all(len(r) <= 10 for r in got["results"]))

    def test_many_seeds_match_exhaustive(self):
        for seed in range(12):
            rng = random.Random(9000 + seed)
            vocab = rng.randint(8, 30)
            doc_count = rng.randint(40, 220)
            docs = []
            for i in range(doc_count):
                terms = {}
                for _ in range(rng.randint(1, 10)):
                    t = rng.randrange(vocab)
                    terms[t] = terms.get(t, 0) + rng.randint(1, 4)
                body = sorted(terms.items())
                length = max(sum(tf for _, tf in body), 1) + rng.randint(0, 8)
                docs.append((i + 1, rng.randrange(6), rng.randrange(500),
                             rng.randrange(1, 512), length, body))
            updates = []
            for _ in range(rng.randint(0, doc_count // 2)):
                doc_id = rng.randrange(1, doc_count + 1)
                if rng.random() < 0.45:
                    updates.append((1, doc_id))
                else:
                    terms = {}
                    for _ in range(rng.randint(1, 8)):
                        t = rng.randrange(vocab)
                        terms[t] = terms.get(t, 0) + rng.randint(1, 3)
                    body = sorted(terms.items())
                    length = max(sum(tf for _, tf in body), 1) + rng.randint(0, 5)
                    updates.append((2, doc_id, rng.randrange(6), rng.randrange(500),
                                    rng.randrange(1, 512), length, body))
            queries = []
            for _ in range(rng.randint(20, 80)):
                qterms = [rng.randrange(vocab) for _ in range(rng.randint(1, 12))]
                if rng.random() < 0.4:
                    qterms += rng.sample(qterms, rng.randint(1, len(qterms)))
                lo = rng.randrange(-50, 500)
                hi = lo + rng.randrange(0, 120)
                queries.append((qterms, rng.choice([0, 1, 3, 8, 30]),
                                rng.choice([-1, 0, 1, 2, 5]), (lo, hi),
                                rng.choice([0, 1, 2, 7, 128, 511])))
            self.assert_matches(docs, vocab, updates, queries)

    def test_dense_ties_with_high_topk(self):
        # 大量完全同分文档，配合较大 top_k，验证并列次序与扩入集合的正确性。
        docs = [(i + 1, 2, 100, 0, 3, [(7, 1)]) for i in range(300)]
        queries = [([7], 50, -1, (0, 200), 0), ([7], 300, -1, (0, 200), 0),
                   ([7, 7, 7], 25, 2, (100, 100), 0)]
        self.assert_matches(docs, 12, [], queries)

    def test_topk_larger_than_candidates(self):
        # top_k 大于命中数时返回全部命中，且顺序仍按分数降序、doc_id 升序。
        docs = [(1, 0, 10, 0, 4, [(1, 1), (2, 1)]), (2, 0, 10, 0, 4, [(1, 1)]),
                (3, 0, 10, 0, 4, [(2, 1)])]
        queries = [([1, 2], 100, -1, (0, 100), 0), ([1], 4096, -1, (0, 100), 0)]
        self.assert_matches(docs, 6, [], queries)

    def test_repeated_deletes_and_overrides_are_idempotent(self):
        docs = [(1, 0, 10, 0, 4, [(1, 1)]), (2, 0, 10, 0, 4, [(1, 1)])]
        # 多次删除幂等；对已删除文档覆盖可复活；再次覆盖以最后一条为准。
        updates = [(1, 1), (1, 1), (2, 1, 0, 10, 0, 5, [(2, 2)]),
                   (2, 1, 0, 11, 0, 6, [(3, 3)]), (1, 2)]
        queries = [([1], 10, -1, (0, 100), 0), ([2], 10, -1, (0, 100), 0),
                   ([3], 10, -1, (0, 100), 0)]
        self.assert_matches(docs, 6, updates, queries)

    def test_negative_and_extreme_timestamps(self):
        docs = [(1, 0, -(2 ** 40), 0, 3, [(1, 1)]), (2, 0, 2 ** 40, 0, 3, [(1, 1)]),
                (3, 0, 0, 0, 3, [(1, 1)])]
        queries = [([1], 10, -1, (-(2 ** 41), -(2 ** 40)), 0),
                   ([1], 10, -1, (2 ** 40, 2 ** 41), 0),
                   ([1], 10, -1, (0, 0), 0)]
        self.assert_matches(docs, 4, [], queries)

    def test_near_tie_scores_around_cutoff(self):
        # 构造长度按序微调的文档，使 BM25 分彼此非常接近，制造截断线附近的近似并列。
        rng = random.Random(2024)
        docs = []
        for i in range(120):
            length = 10 + (i % 9)
            docs.append((i + 1, 0, 100, 0, length, [(5, 1 + (i % 3)), (6, 1 + (i % 2))]))
        queries = []
        for k in (1, 5, 10, 30, 60):
            for terms in ([5], [6], [5, 6], [5, 5, 6]):
                queries.append((terms, k, -1, (0, 200), 0))
        # 再混入随机长度扰动，进一步压缩分差。
        for _ in range(30):
            i = rng.randrange(120)
            length = rng.randint(8, 24)
            docs[i] = (i + 1, 0, 100, 0, length, [(5, rng.randint(1, 4)), (6, rng.randint(1, 2))])
        self.assert_matches(docs, 10, [], queries)

    def test_boundary_term_count_and_topk_values(self):
        # 每篇文档取互不重复的 8 个词项，满足语料“文档内词项严格递增”的格式约束。
        docs = []
        for i in range(40):
            base = (i * 7) % 23
            body = [((base + j) % 30, 1) for j in range(8)]
            body = sorted(set(body))
            docs.append((i + 1, 0, 10, 0, 20, body))
        corpus = self.folder / "bnd_c.bin"
        write_corpus(corpus, 30, docs)

        def run(queries, code=0):
            qf = self.folder / "bnd_q.bin"
            write_queries(qf, queries)
            proc = subprocess.run([sys.executable, "-B", "bm25idx.py", "search", "--corpus",
                                   str(corpus), "--queries", str(qf)], cwd=ROOT,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
            return json.loads(proc.stdout)

        # 恰好 64 个词项（含重复）合法；65 个拒绝。
        q64 = [t % 30 for t in range(64)]
        self.assertEqual(max(q64), 29)
        ok = run([(q64, 10, -1, (0, 100), 0)])
        self.assertTrue(ok["ok"])
        bad = run([([t % 30 for t in range(65)], 10, -1, (0, 100), 0)], code=1)
        self.assertEqual(bad["error_code"], "ERR_QUERY_CAP")
        # top_k=4096 合法，4097 拒绝；top_k=0 返回空。
        ok = run([([1], 4096, -1, (0, 100), 0), ([1], 0, -1, (0, 100), 0)])
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["results"][1], [])
        bad = run([([1], 4097, -1, (0, 100), 0)], code=1)
        self.assertEqual(bad["error_code"], "ERR_ARGUMENT")

    def test_generated_scale_matches_exhaustive(self):
        # 用仓库自带生成器产出较大语料，再用独立穷举实现逐值复算。
        folder = self.folder / "scale"
        folder.mkdir(exist_ok=True)
        proc = subprocess.run(
            [sys.executable, "-B", "bm25idx.py", "gen", "--out", str(folder), "--docs", "1500",
             "--vocab", "300", "--updates", "400", "--queries", "120", "--top-k", "12",
             "--seed", "77"],
            cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        def parse_corpus(path):
            raw = path.read_bytes()
            _, count, vocab, postings = CORPUS_HEAD.unpack_from(raw, 0)
            at = CORPUS_HEAD.size
            docs = []
            for _ in range(count):
                doc_id, tenant, ts, tags, tc, length = DOC_HEAD.unpack_from(raw, at)
                at += DOC_HEAD.size
                body = []
                for _ in range(tc):
                    term, tf = POSTING.unpack_from(raw, at)
                    at += POSTING.size
                    body.append((term, tf))
                docs.append((doc_id, tenant, ts, tags, length, body))
            self.assertEqual(at, len(raw))
            return docs, vocab, postings

        def parse_updates(path):
            raw = path.read_bytes()
            _, count = UPDATE_HEAD.unpack_from(raw, 0)
            at = UPDATE_HEAD.size
            rows = []
            for _ in range(count):
                op, doc_id, tenant, ts, tags, tc, length = UPDATE_ROW.unpack_from(raw, at)
                at += UPDATE_ROW.size
                body = []
                for _ in range(tc):
                    term, tf = POSTING.unpack_from(raw, at)
                    at += POSTING.size
                    body.append((term, tf))
                rows.append((op, doc_id, tenant, ts, tags, length, body) if op == 2
                            else (op, doc_id))
            self.assertEqual(at, len(raw))
            return rows

        def parse_queries(path):
            raw = path.read_bytes()
            _, count = QUERY_HEAD.unpack_from(raw, 0)
            at = QUERY_HEAD.size
            batch = []
            for _ in range(count):
                tc, top_k, tenant, lo, hi, tags = QUERY_ROW.unpack_from(raw, at)
                at += QUERY_ROW.size
                terms = list(struct.unpack("<%dI" % tc, raw[at:at + 4 * tc]))
                at += 4 * tc
                batch.append((terms, top_k, tenant, (lo, hi), tags))
            self.assertEqual(at, len(raw))
            return batch

        docs, vocab, _ = parse_corpus(folder / "corpus.bin")
        updates = parse_updates(folder / "updates.bin")
        queries = parse_queries(folder / "queries.bin")
        want, n, postings, avgdl = exhaustive(docs, vocab, updates, queries)
        got = self.cli_search(folder / "corpus.bin", folder / "queries.bin",
                              folder / "updates.bin")
        self.assertEqual(got["docs_active"], n)
        self.assertEqual(got["postings"], postings)
        self.assertAlmostEqual(got["avgdl"], avgdl, delta=1e-12)
        for i, (exp, hits) in enumerate(zip(want, got["results"])):
            self.assertEqual([h["doc_id"] for h in hits], [d for d, _ in exp], f"q{i}")
            for h, (_, score) in zip(hits, exp):
                self.assertAlmostEqual(h["score"], score, delta=1e-9, msg=f"q{i} score")
        # 不带更新时同样必须与穷举一致。
        want0, n0, post0, avg0 = exhaustive(docs, vocab, [], queries)
        got0 = self.cli_search(folder / "corpus.bin", folder / "queries.bin")
        self.assertEqual((got0["docs_active"], got0["postings"]), (n0, post0))
        self.assertAlmostEqual(got0["avgdl"], avg0, delta=1e-12)
        for i, (exp, hits) in enumerate(zip(want0, got0["results"])):
            self.assertEqual([h["doc_id"] for h in hits], [d for d, _ in exp], f"no-up q{i}")


if __name__ == "__main__":
    unittest.main()
