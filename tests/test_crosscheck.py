import math
import random
import struct
import tempfile
import unittest
from pathlib import Path

from cosidx import search

HEAD = struct.Struct("<8sQQ")
ROW = struct.Struct("<IIqQII")
QUERY = struct.Struct("<IIqqQII")
ENTRY = struct.Struct("<IId")
ANY = 2**32 - 1


def pack(magic, layout, records, vocab):
    return HEAD.pack(magic, len(records), vocab) + b"".join(
        layout.pack(*meta) + b"".join(ENTRY.pack(t, 0, v) for t, v in vec)
        for meta, vec in records)


def reference(corpus, updates, queries):
    """Independent, deliberately simple brute-force implementation."""
    def parse(path, magic, layout):
        data = Path(path).read_bytes()
        name, count, vocab = HEAD.unpack_from(data, 0)
        assert name == magic
        pos = HEAD.size
        out = []
        for _ in range(count):
            meta = layout.unpack_from(data, pos)
            pos += layout.size
            nnz = meta[-2]
            vec = {}
            for _ in range(nnz):
                term, _, weight = ENTRY.unpack_from(data, pos)
                pos += ENTRY.size
                vec[term] = weight
            out.append((meta, vec))
        return vocab, out

    vocab, base = parse(corpus, b"COSDOC1\0", ROW)
    live = {}
    for (i, tenant, stamp, tags, _, op), vec in base:
        live[i] = (tenant, stamp, tags, vec)
    if updates:
        _, log = parse(updates, b"COSUPD1\0", ROW)
        for (i, tenant, stamp, tags, _, op), vec in log:
            if op:
                live.pop(i, None)
            else:
                live[i] = (tenant, stamp, tags, vec)

    def norm(v):
        peak = max((abs(x) for x in v.values()), default=0.0)
        if not peak:
            return 0.0
        return math.sqrt(sum((x / peak) ** 2 for x in v.values())) * peak

    _, batch = parse(queries, b"COSQRY1\0", QUERY)
    rows = []
    for (k, tenant, lo, hi, tags, _, _), qv in batch:
        qn = norm(qv)
        if not qn or not k:
            rows.append([])
            continue
        scored = {}
        for doc, (dt, ds, dtags, dv) in live.items():
            dn = norm(dv)
            if not dn or not (lo <= ds <= hi) or (dtags & tags) != tags:
                continue
            if tenant != ANY and dt != tenant:
                continue
            dot = 0.0
            for term in sorted(qv):  # ascending term order, like the engine
                if term in dv:
                    dot += (qv[term] / qn) * (dv[term] / dn)
            scored[doc] = max(-1.0, min(1.0, dot))
        ordered = sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))
        rows.append(ordered[:k])
    return rows, live


class CrossCheck(unittest.TestCase):
    def test_random_datasets_match_reference(self):
        rng = random.Random(1234)
        for trial in range(24):
            vocab = rng.randint(4, 40)
            n_docs = rng.randint(1, 60)
            with tempfile.TemporaryDirectory(dir=".") as d:
                root = Path(d)
                docs = []
                for doc in range(1, n_docs + 1):
                    terms = sorted(rng.sample(range(vocab), rng.randint(0, 5)))
                    scale = rng.choice([1.0, 1e200, 1e-200, 1e150, 1e-150])
                    vec = [(t, rng.choice([-1.0, 1.0]) * rng.uniform(0.01, 5.0) * scale)
                           for t in terms]
                    docs.append(((doc, rng.randrange(4), rng.randrange(0, 50),
                                  1 << rng.randrange(4), len(vec), 0), vec))
                corpus = root / "c"
                corpus.write_bytes(pack(b"COSDOC1", ROW, docs, vocab))

                log_records = []
                for _ in range(rng.randint(0, 12)):
                    doc = rng.randint(1, n_docs + 4)
                    if rng.random() < 0.3:
                        log_records.append(((doc, 0, 0, 0, 0, 1), []))
                    else:
                        terms = sorted(rng.sample(range(vocab), rng.randint(1, 4)))
                        vec = [(t, rng.uniform(-4.0, 4.0)) for t in terms]
                        log_records.append(((doc, rng.randrange(4), rng.randrange(0, 50),
                                             1 << rng.randrange(4), len(vec), 0), vec))
                updates = root / "u"
                updates.write_bytes(pack(b"COSUPD1", ROW, log_records, vocab))

                queries = []
                for _ in range(rng.randint(1, 10)):
                    terms = sorted(rng.sample(range(vocab), rng.randint(0, 4)))
                    qscale = rng.choice([1.0, 1e200, 1e-200])
                    vec = [(t, rng.uniform(-3.0, 3.0) * qscale) for t in terms]
                    queries.append(((rng.randint(0, 8),
                                     rng.choice([ANY, rng.randrange(4)]),
                                     rng.randrange(0, 30), rng.randrange(30, 60),
                                     rng.choice([0, 1, 3]), len(vec), 0), vec))
                qfile = root / "q"
                qfile.write_bytes(pack(b"COSQRY1", QUERY, queries, vocab))

                got = search(corpus, updates, qfile)["results"]
                want, _ = reference(corpus, updates, qfile)
                self.assertEqual(len(got), len(want))
                for g, w in zip(got, want):
                    self.assertEqual([d for d, _ in g], [d for d, _ in w])
                    for (_, gs), (_, ws) in zip(g, w):
                        self.assertTrue(math.isclose(gs, ws, rel_tol=0, abs_tol=1e-12),
                                        (gs, ws))


if __name__ == "__main__":
    unittest.main()

