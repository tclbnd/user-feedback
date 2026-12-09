"""Generate and search immutable sparse vector snapshots with an ordered update log."""
import argparse
import ctypes as C
import json
import math
import mmap
import struct
import os
from pathlib import Path
import resource
import sys
import tempfile
import time

U64 = C.c_uint64
U32 = C.c_uint32
LIB = C.CDLL(str(Path(__file__).with_name("libcoscore.dylib")))
LIB.cos_gen.argtypes = [C.c_char_p] * 3 + [C.c_uint] * 6
LIB.cos_shape.argtypes = [C.c_char_p, C.POINTER(U64), C.POINTER(U64)]


def check(status):
    if status:
        raise ValueError({1: "ERR_IO", 2: "ERR_FORMAT", 3: "ERR_MEMORY"}.get(status, "ERR_FORMAT"))


def generate(folder, docs, vocab, updates, queries, top_k, seed):
    if any(not 0 <= value < 2**32 for value in (docs, vocab, updates, queries, top_k, seed)):
        raise ValueError("ERR_FORMAT")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = tuple(folder / name for name in ("corpus.bin", "updates.bin", "queries.bin"))
    check(LIB.cos_gen(*map(os.fsencode, paths), docs, vocab, updates, queries, top_k, seed))
    return paths


HEADER = struct.Struct("<8sQQ")
ROW = struct.Struct("<IIqQII")
QUERY = struct.Struct("<IIqqQII")
ENTRY = struct.Struct("<IId")
ANY_TENANT = 2**32 - 1


def load(path, magic, layout):
    with open(path, "rb") as file:
        if os.fstat(file.fileno()).st_size < HEADER.size:
            raise ValueError("ERR_FORMAT")
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as source:
            name, count, vocab = HEADER.unpack_from(source)
            if name != magic or not 1 <= vocab <= 1000000 or count > 1000000:
                raise ValueError("ERR_FORMAT")
            pos = HEADER.size
            records = []
            for _ in range(count):
                if pos + layout.size > len(source):
                    raise ValueError("ERR_FORMAT")
                meta = layout.unpack_from(source, pos)
                pos += layout.size
                nnz = meta[-2]
                if nnz > 256 or pos + nnz * ENTRY.size > len(source):
                    raise ValueError("ERR_FORMAT")
                vector = {}
                last = -1
                for _ in range(nnz):
                    term, reserved, weight = ENTRY.unpack_from(source, pos)
                    pos += ENTRY.size
                    if not last < term < vocab or reserved or not math.isfinite(weight):
                        raise ValueError("ERR_FORMAT")
                    vector[term] = weight
                    last = term
                records.append((meta, vector))
            if pos != len(source):
                raise ValueError("ERR_FORMAT")
            return vocab, records


def magnitude(vector):
    return math.sqrt(sum(x * x for x in vector.values()))


def search(corpus, updates, queries):
    start = time.perf_counter()
    count, slots = U64(), U64()
    check(LIB.cos_shape(os.fsencode(queries), C.byref(count), C.byref(slots)))
    vocab, original = load(corpus, b"COSDOC1\0", ROW)
    live, norms = {}, {}
    previous = 0
    for (id_, tenant, stamp, tags, _, op), vector in original:
        if id_ <= previous or tenant >= 16 or op:
            raise ValueError("ERR_FORMAT")
        previous = id_
        live[id_] = tenant, stamp, tags, vector
        norms[id_] = magnitude(vector)
    if updates:
        log_vocab, log = load(updates, b"COSUPD1\0", ROW)
        if log_vocab != vocab:
            raise ValueError("ERR_FORMAT")
        for (id_, tenant, stamp, tags, nnz, op), vector in log:
            if not id_ or tenant >= 16 or op > 1 or (op and (tenant or stamp or tags or nnz)):
                raise ValueError("ERR_FORMAT")
            if op:
                live.pop(id_, None)
            else:
                live[id_] = tenant, stamp, tags, vector
                norms.setdefault(id_, magnitude(vector))
    query_vocab, batch = load(queries, b"COSQRY1\0", QUERY)
    if query_vocab != vocab:
        raise ValueError("ERR_FORMAT")
    postings = {}
    tenants = [[] for _ in range(16)]
    ordered = sorted(live)
    total = 0
    for id_ in ordered:
        tenant, stamp, tags, vector = live[id_]
        if not norms[id_]:
            continue
        tenants[tenant].append(id_)
        for term, value in vector.items():
            if value:
                postings.setdefault((term, tenant), []).append((id_, value))
                total += 1
    rows, scored = [], 0
    for (k, tenant, low, high, tags, _, _), query in batch:
        norm = magnitude(query)
        if not norm or not k:
            rows.append([])
            continue
        groups = range(16) if tenant == ANY_TENANT else (tenant,)
        candidates = {}
        for term, weight in query.items():
            if not weight:
                continue
            q = weight / norm
            for group in groups:
                for id_, value in postings.get((term, group), ()):
                    _, stamp, doc_tags, _ = live[id_]
                    if low <= stamp <= high and doc_tags & tags == tags:
                        candidates[id_] = candidates.get(id_, 0.0) + q * (value / norms[id_])
        scored += len(candidates)
        if sum(value > 0 for value in candidates.values()) < k:
            eligible = ordered if tenant == ANY_TENANT else tenants[tenant]
            zeros = 0
            for id_ in eligible:
                _, stamp, doc_tags, _ = live[id_]
                if norms[id_] and low <= stamp <= high and doc_tags & tags == tags:
                    if candidates.setdefault(id_, 0.0) == 0.0:
                        zeros += 1
                        if zeros == k:
                            break
        hits = sorted(candidates.items(), key=lambda entry: -entry[1])
        rows.append([(id_, max(-1.0, min(1.0, value))) for id_, value in hits[0:k]])
    return dict(ok=True, docs=len(original), active=len(live), postings=total, scored=scored,
                pruned=0, returned=sum(map(len, rows)), queries=count.value,
                seconds=time.perf_counter() - start, results=rows)


def peak_rss():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else rss * 1024


def bench(args):
    with tempfile.TemporaryDirectory(prefix=".cos-", dir=Path.cwd()) as directory:
        result = search(*generate(directory, args.docs, args.vocab, args.updates,
                                  args.queries, args.top_k, args.seed))
    digest = 0xCBF29CE484222325
    score_sum = 0.0
    for row in result.pop("results"):
        digest = ((digest ^ len(row)) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
        for doc_id, score in row:
            digest = ((digest ^ doc_id) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
            score_sum += score
    return dict(result, checksum=digest, score_sum=score_sum, rss_bytes=peak_rss(),
                updates=args.updates, vocab=args.vocab)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("gen")
    create.add_argument("--out", required=True, type=Path)
    run = commands.add_parser("search")
    run.add_argument("--corpus", required=True, type=Path)
    run.add_argument("--updates", type=Path)
    run.add_argument("--queries", required=True, type=Path)
    timing = commands.add_parser("bench")
    for command in (create, timing):
        for name, default in (("docs", 200000), ("vocab", 20000), ("updates", 10000),
                              ("queries", 2000), ("top-k", 10), ("seed", 52)):
            command.add_argument("--" + name, type=int, default=default)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.out, args.docs, args.vocab, args.updates, args.queries, args.top_k, args.seed)
            result = {"ok": True, "docs": args.docs, "updates": args.updates, "queries": args.queries}
        elif args.command == "search":
            result = search(args.corpus, args.updates, args.queries)
        else:
            result = bench(args)
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc) if isinstance(exc, ValueError) else "ERR_IO"}))
        return 1
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
