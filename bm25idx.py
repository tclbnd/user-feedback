"""稀疏 BM25 倒排索引的批量 Top-K 检索命令行。"""
import argparse
import ctypes
import json
import os
import resource
import struct
import sys
import time
from pathlib import Path

ERROR_CODES = (None, "ERR_IO", "ERR_FORMAT", "ERR_ARGUMENT", "ERR_QUERY_CAP", "ERR_MEMORY")

CORPUS_HEAD = struct.Struct("<8sqqq")
DOC_HEAD = struct.Struct("<IiqIHH")
POSTING = struct.Struct("<IH")
UPDATE_HEAD = struct.Struct("<8sq")
UPDATE_ROW = struct.Struct("<HIiqIHH")
QUERY_HEAD = struct.Struct("<8sq")
QUERY_ROW = struct.Struct("<HHiqqI")
TERM_ID = struct.Struct("<I")

MAX_BATCH = 32
MAX_QUERY_TERMS = 16

INT32 = ctypes.c_int32
INT64 = ctypes.c_int64
UINT64 = ctypes.c_uint64
DOUBLE = ctypes.c_double
PATH = ctypes.c_char_p


class TaskError(Exception):
    pass


def check(status):
    if status:
        raise TaskError(ERROR_CODES[status] if 0 < status < len(ERROR_CODES) else "ERR_FORMAT")


def bind(library, name, *argtypes, result=ctypes.c_int):
    function = getattr(library, name)
    function.argtypes = argtypes
    function.restype = result
    return function


def encode(path):
    return os.fsencode(str(path)) if path else b""


class Core:
    def __init__(self):
        library = ctypes.CDLL(str(Path(__file__).resolve().with_name("libbm25core.dylib")))
        self.gen_corpus = bind(library, "bm_gen_corpus", PATH, INT64, INT64, UINT64)
        self.gen_updates = bind(library, "bm_gen_updates", PATH, INT64, INT64, INT64, UINT64)
        self.gen_queries = bind(library, "bm_gen_queries", PATH, INT64, INT64, INT32, INT32, UINT64)
        self.idf = bind(library, "bm_idf", INT64, INT64, result=DOUBLE)
        self.term_score = bind(library, "bm_term_score", DOUBLE, INT32, INT32, DOUBLE,
                               result=DOUBLE)
        self.doc_score = bind(library, "bm_doc_score", ctypes.POINTER(INT32),
                              ctypes.POINTER(INT32), INT32, ctypes.POINTER(INT32),
                              ctypes.POINTER(DOUBLE), INT32, INT32, DOUBLE, result=DOUBLE)
        self.select = bind(library, "bm_select_topk", ctypes.POINTER(INT32),
                           ctypes.POINTER(DOUBLE), INT64, INT32, ctypes.POINTER(INT32),
                           ctypes.POINTER(DOUBLE))

    def generate(self, folder, docs, vocab, updates, queries, top_k, terms, seed):
        folder.mkdir(parents=True, exist_ok=True)
        check(self.gen_corpus(encode(folder / "corpus.bin"), docs, vocab, seed))
        check(self.gen_updates(encode(folder / "updates.bin"), docs, vocab, updates, seed))
        check(self.gen_queries(encode(folder / "queries.bin"), queries, vocab, top_k, terms, seed))


def read_file(path):
    try:
        return Path(path).read_bytes()
    except OSError as exception:
        raise TaskError("ERR_IO") from exception


def load_corpus(path):
    raw = read_file(path)
    if len(raw) < CORPUS_HEAD.size or raw[:8] != b"BM25CRP1":
        raise TaskError("ERR_FORMAT")
    _, docs, vocab, postings = CORPUS_HEAD.unpack_from(raw, 0)
    if docs <= 0 or vocab <= 0 or postings < docs:
        raise TaskError("ERR_FORMAT")
    table = {}
    order = []
    index = {}
    at = CORPUS_HEAD.size
    total_len = 0
    seen = 0
    previous = 0
    try:
        for _ in range(docs):
            doc_id, tenant, ts, tags, terms, length = DOC_HEAD.unpack_from(raw, at)
            at += DOC_HEAD.size
            if doc_id <= previous or tenant < 0 or terms == 0 or length == 0:
                raise TaskError("ERR_FORMAT")
            previous = doc_id
            body = {}
            weight = 0
            last = -1
            for _ in range(terms):
                term, tf = POSTING.unpack_from(raw, at)
                at += POSTING.size
                if term >= vocab or term <= last or tf == 0:
                    raise TaskError("ERR_FORMAT")
                last = term
                weight += tf
                body[term] = tf
                index.setdefault(term, []).append((doc_id, tf))
            if weight > length or length > 4096:
                raise TaskError("ERR_FORMAT")
            table[doc_id] = {"doc_id": doc_id, "tenant": tenant, "ts": ts, "tags": tags,
                             "length": length, "terms": body, "alive": True}
            order.append(doc_id)
            total_len += length
            seen += terms
    except struct.error as exception:
        raise TaskError("ERR_FORMAT") from exception
    if at != len(raw) or seen != postings:
        raise TaskError("ERR_FORMAT")
    return {"docs": docs, "vocab": vocab, "table": table, "order": order, "index": index,
            "active": docs, "postings": postings, "avgdl": total_len / docs,
            "df": {term: len(rows) for term, rows in index.items()}}


def apply_updates(data, path):
    raw = read_file(path)
    if len(raw) < UPDATE_HEAD.size or raw[:8] != b"BM25UPD1":
        raise TaskError("ERR_FORMAT")
    _, count = UPDATE_HEAD.unpack_from(raw, 0)
    if count < 0:
        raise TaskError("ERR_FORMAT")
    at = UPDATE_HEAD.size
    try:
        for _ in range(count):
            op, doc_id, tenant, ts, tags, terms, length = UPDATE_ROW.unpack_from(raw, at)
            at += UPDATE_ROW.size
            row = data["table"].get(doc_id)
            if row is None or op not in (1, 2):
                raise TaskError("ERR_FORMAT")
            if op == 1:
                if terms:
                    raise TaskError("ERR_FORMAT")
                row["alive"] = False
                continue
            if terms == 0 or length == 0 or length > 4096 or tenant < 0:
                raise TaskError("ERR_FORMAT")
            body = {}
            weight = 0
            last = -1
            for _ in range(terms):
                term, tf = POSTING.unpack_from(raw, at)
                at += POSTING.size
                if term >= data["vocab"] or term <= last or tf == 0:
                    raise TaskError("ERR_FORMAT")
                last = term
                weight += tf
                body[term] = tf
            if weight > length:
                raise TaskError("ERR_FORMAT")
            row["tenant"] = tenant
            row["ts"] = ts
            row["tags"] = tags
            row["length"] = length
            row["terms"] = body
            row["alive"] = True
    except struct.error as exception:
        raise TaskError("ERR_FORMAT") from exception
    if at != len(raw):
        raise TaskError("ERR_FORMAT")


def read_queries(path):
    raw = read_file(path)
    if len(raw) < QUERY_HEAD.size or raw[:8] != b"BM25QRY1":
        raise TaskError("ERR_FORMAT")
    _, count = QUERY_HEAD.unpack_from(raw, 0)
    if count < 0:
        raise TaskError("ERR_FORMAT")
    at = QUERY_HEAD.size
    batch = []
    try:
        for _ in range(count):
            terms, top_k, tenant, ts_min, ts_max, tags = QUERY_ROW.unpack_from(raw, at)
            at += QUERY_ROW.size
            ids = []
            for _ in range(terms):
                ids.append(TERM_ID.unpack_from(raw, at)[0])
                at += TERM_ID.size
            batch.append({"terms": ids, "top_k": top_k, "tenant": tenant, "ts_min": ts_min,
                          "ts_max": ts_max, "tags": tags})
    except struct.error as exception:
        raise TaskError("ERR_FORMAT") from exception
    if at != len(raw):
        raise TaskError("ERR_FORMAT")
    return batch


def answer(core, data, query):
    if len(query["terms"]) > MAX_QUERY_TERMS:
        raise TaskError("ERR_QUERY_CAP")
    if query["top_k"] <= 0 or not query["terms"]:
        raise TaskError("ERR_ARGUMENT")
    if query["top_k"] > 4096:
        raise TaskError("ERR_ARGUMENT")
    index = data["index"]
    table = data["table"]
    avgdl = data["avgdl"]
    active = data["active"]
    tenant = query["tenant"]
    tags = query["tags"]
    asked = sorted(set(query["terms"]))
    for term in asked:
        if term >= data["vocab"]:
            raise TaskError("ERR_FORMAT")
    width = len(asked)
    query_terms = (INT32 * width)(*asked)
    query_idf = (DOUBLE * width)(*[core.idf(active, data["df"].get(term, 0)) for term in asked])
    candidates = {}
    for term in asked:
        for doc_id, _ in index.get(term, ()):
            candidates[doc_id] = True
    picked = []
    values = []
    for doc_id in candidates:
        row = table[doc_id]
        if not row["alive"]:
            continue
        if tenant >= 0 and row["tenant"] != tenant:
            continue
        if row["ts"] < query["ts_min"] or row["ts"] >= query["ts_max"]:
            continue
        if tags and not row["tags"] & tags:
            continue
        body = row["terms"]
        count = len(body)
        doc_terms = (INT32 * count)(*body.keys())
        doc_tfs = (INT32 * count)(*body.values())
        picked.append(doc_id)
        values.append(core.doc_score(doc_terms, doc_tfs, count, query_terms, query_idf, width,
                                     row["length"], avgdl))
    size = len(picked)
    if size == 0:
        return []
    ids = (INT32 * size)(*picked)
    values = (DOUBLE * size)(*values)
    top_k = query["top_k"]
    out_ids = (INT32 * top_k)()
    out_values = (DOUBLE * top_k)()
    kept = core.select(ids, values, size, top_k, out_ids, out_values)
    return [{"doc_id": out_ids[i], "score": out_values[i]} for i in range(kept)]


def run_batch(core, data, batch):
    if len(batch) > MAX_BATCH:
        raise TaskError("ERR_QUERY_CAP")
    return [answer(core, data, query) for query in batch]


def emit(data):
    print(json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")))


def peak_rss():
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


def search(core, args):
    start = time.perf_counter()
    data = load_corpus(args.corpus)
    if args.updates:
        apply_updates(data, args.updates)
    batch = read_queries(args.queries)
    results = run_batch(core, data, batch)
    elapsed = time.perf_counter() - start
    emit({"ok": True, "docs_total": data["docs"], "docs_active": data["active"],
          "postings": data["postings"], "avgdl": data["avgdl"], "queries": len(batch),
          "returned": sum(len(item) for item in results), "seconds": elapsed,
          "results": results})
    return 0


def clear(folder):
    for name in ("corpus.bin", "updates.bin", "queries.bin"):
        try:
            os.unlink(folder / name)
        except OSError:
            pass
    try:
        os.rmdir(folder)
    except OSError:
        pass


def digest(results):
    value = 0xCBF29CE484222325
    total = 0.0
    for hits in results:
        value = ((value ^ (len(hits) & 0xFFFFFFFF)) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
        for hit in hits:
            value = ((value ^ (hit["doc_id"] & 0xFFFFFFFF)) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
            total += hit["score"]
    return value, total


def bench(core, args):
    folder = Path(args.work)
    clear(folder)
    try:
        start = time.perf_counter()
        core.generate(folder, args.docs, args.vocab, args.updates, args.queries, args.top_k, 0,
                      args.seed)
        generation = time.perf_counter() - start
        start = time.perf_counter()
        data = load_corpus(folder / "corpus.bin")
        apply_updates(data, folder / "updates.bin")
        batch = read_queries(folder / "queries.bin")
        results = []
        for begin in range(0, len(batch), MAX_BATCH):
            results.extend(run_batch(core, data, batch[begin:begin + MAX_BATCH]))
        elapsed = time.perf_counter() - start
    finally:
        clear(folder)
    checksum, total = digest(results)
    emit({"ok": True, "docs": args.docs, "vocab": args.vocab, "updates": args.updates,
          "queries": args.queries, "top_k": args.top_k, "generation_seconds": generation,
          "seconds": elapsed, "rss_bytes": peak_rss(), "docs_active": data["active"],
          "postings": data["postings"], "avgdl": data["avgdl"],
          "returned": sum(len(item) for item in results),
          "scored": sum(len(item) for item in results), "checksum": checksum, "score_sum": total})
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("gen")
    gen.add_argument("--out", type=Path, required=True)
    gen.add_argument("--docs", type=int, default=20000)
    gen.add_argument("--vocab", type=int, default=20000)
    gen.add_argument("--updates", type=int, default=0)
    gen.add_argument("--queries", type=int, default=64)
    gen.add_argument("--top-k", type=int, default=10, dest="top_k")
    gen.add_argument("--terms", type=int, default=0)
    gen.add_argument("--seed", type=int, default=7)
    find = commands.add_parser("search")
    find.add_argument("--corpus", type=Path, required=True)
    find.add_argument("--queries", type=Path, required=True)
    find.add_argument("--updates", type=Path, default=None)
    measure = commands.add_parser("bench")
    measure.add_argument("--docs", type=int, default=200000)
    measure.add_argument("--vocab", type=int, default=20000)
    measure.add_argument("--updates", type=int, default=10000)
    measure.add_argument("--queries", type=int, default=2000)
    measure.add_argument("--top-k", type=int, default=10, dest="top_k")
    measure.add_argument("--seed", type=int, default=20261209)
    measure.add_argument("--work", type=Path, default=Path(".bm25idx-bench"))
    args = parser.parse_args()
    try:
        core = Core()
    except OSError as exception:
        print(f"ERR_LIBRARY: {exception}", file=sys.stderr)
        return 3
    try:
        if args.command == "gen":
            core.generate(args.out, args.docs, args.vocab, args.updates, args.queries, args.top_k,
                          args.terms, args.seed)
            emit({"ok": True, "docs": args.docs, "vocab": args.vocab, "updates": args.updates,
                  "queries": args.queries, "out": str(args.out)})
            return 0
        if args.command == "search":
            return search(core, args)
        return bench(core, args)
    except TaskError as exception:
        emit({"ok": False, "error_code": str(exception)})
        return 1
    except (OSError, ValueError, OverflowError) as exception:
        print(f"BAD_REQUEST: {exception}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
