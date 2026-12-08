"""稀疏 BM25 倒排索引的批量 Top-K 检索命令行。"""
import argparse
import ctypes
import json
import os
import resource
import sys
import time
from pathlib import Path

ERROR_CODES = (None, "ERR_IO", "ERR_FORMAT", "ERR_ARGUMENT", "ERR_QUERY_CAP", "ERR_MEMORY")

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
    return os.fsencode(str(path)) if path else None


class Core:
    def __init__(self):
        library = ctypes.CDLL(str(Path(__file__).resolve().with_name("libbm25core.dylib")))
        self.gen_corpus = bind(library, "bm_gen_corpus", PATH, INT64, INT64, UINT64)
        self.gen_updates = bind(library, "bm_gen_updates", PATH, INT64, INT64, INT64, UINT64)
        self.gen_queries = bind(library, "bm_gen_queries", PATH, INT64, INT64, INT32, INT32,
                                UINT64)
        self.idf = bind(library, "bm_idf", INT64, INT64, result=DOUBLE)
        self.term_score = bind(library, "bm_term_score", DOUBLE, INT32, INT32, DOUBLE,
                               result=DOUBLE)
        self.run_json = bind(library, "bm_run_search_json", PATH, PATH, PATH,
                             ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(INT64),
                             ctypes.POINTER(INT64), ctypes.POINTER(INT64),
                             ctypes.POINTER(DOUBLE), ctypes.POINTER(INT64),
                             ctypes.POINTER(INT64), ctypes.POINTER(UINT64),
                             ctypes.POINTER(DOUBLE))
        self.json_free = bind(library, "bm_json_free", ctypes.c_char_p)

    def generate(self, folder, docs, vocab, updates, queries, top_k, terms, seed):
        folder.mkdir(parents=True, exist_ok=True)
        check(self.gen_corpus(encode(folder / "corpus.bin"), docs, vocab, seed))
        check(self.gen_updates(encode(folder / "updates.bin"), docs, vocab, updates, seed))
        check(self.gen_queries(encode(folder / "queries.bin"), queries, vocab, top_k, terms,
                               seed))

    def search(self, corpus, updates, queries):
        raw_json = ctypes.c_char_p()
        docs_total = INT64()
        docs_active = INT64()
        postings = INT64()
        avgdl = DOUBLE()
        n_queries = INT64()
        returned = INT64()
        checksum = UINT64()
        score_sum = DOUBLE()
        up = ctypes.c_char_p(encode(updates)) if updates is not None else ctypes.c_char_p(None)
        check(self.run_json(ctypes.c_char_p(encode(corpus)), up,
                            ctypes.c_char_p(encode(queries)), ctypes.byref(raw_json),
                            ctypes.byref(docs_total), ctypes.byref(docs_active),
                            ctypes.byref(postings), ctypes.byref(avgdl),
                            ctypes.byref(n_queries), ctypes.byref(returned),
                            ctypes.byref(checksum), ctypes.byref(score_sum)))
        try:
            # 原生层已产出严格 JSON，这里只做一次解析，不再逐命中构造字典。
            hits = json.loads(raw_json.value.decode("ascii"))
        finally:
            self.json_free(raw_json)
        stats = {"docs_total": docs_total.value, "docs_active": docs_active.value,
                 "postings": postings.value, "avgdl": avgdl.value,
                 "queries": n_queries.value, "returned": returned.value,
                 "checksum": checksum.value, "score_sum": score_sum.value}
        return hits, stats

    def search_stats(self, corpus, updates, queries):
        """bench 专用：只取统计与摘要，跳过结果 JSON 的宿主侧解析以压低驻留。"""
        raw_json = ctypes.c_char_p()
        docs_total = INT64()
        docs_active = INT64()
        postings = INT64()
        avgdl = DOUBLE()
        n_queries = INT64()
        returned = INT64()
        checksum = UINT64()
        score_sum = DOUBLE()
        up = ctypes.c_char_p(encode(updates)) if updates is not None else ctypes.c_char_p(None)
        check(self.run_json(ctypes.c_char_p(encode(corpus)), up,
                            ctypes.c_char_p(encode(queries)), ctypes.byref(raw_json),
                            ctypes.byref(docs_total), ctypes.byref(docs_active),
                            ctypes.byref(postings), ctypes.byref(avgdl),
                            ctypes.byref(n_queries), ctypes.byref(returned),
                            ctypes.byref(checksum), ctypes.byref(score_sum)))
        self.json_free(raw_json)
        return {"docs_total": docs_total.value, "docs_active": docs_active.value,
                "postings": postings.value, "avgdl": avgdl.value,
                "queries": n_queries.value, "returned": returned.value,
                "checksum": checksum.value, "score_sum": score_sum.value}


def emit(data):
    print(json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")))


def peak_rss():
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


def run_search(core, args):
    start = time.perf_counter()
    results, stats = core.search(args.corpus, args.updates, args.queries)
    elapsed = time.perf_counter() - start
    emit({"ok": True, "docs_total": stats["docs_total"], "docs_active": stats["docs_active"],
          "postings": stats["postings"], "avgdl": stats["avgdl"], "queries": stats["queries"],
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


def run_bench(core, args):
    folder = Path(args.work)
    clear(folder)
    try:
        start = time.perf_counter()
        core.generate(folder, args.docs, args.vocab, args.updates, args.queries, args.top_k, 0,
                      args.seed)
        generation = time.perf_counter() - start
        start = time.perf_counter()
        stats = core.search_stats(folder / "corpus.bin", folder / "updates.bin",
                                  folder / "queries.bin")
        elapsed = time.perf_counter() - start
    finally:
        clear(folder)
    returned = stats["returned"]
    emit({"ok": True, "docs": args.docs, "vocab": args.vocab, "updates": args.updates,
          "queries": args.queries, "top_k": args.top_k, "generation_seconds": generation,
          "seconds": elapsed, "rss_bytes": peak_rss(), "docs_active": stats["docs_active"],
          "postings": stats["postings"], "avgdl": stats["avgdl"], "returned": returned,
          "scored": returned, "checksum": stats["checksum"], "score_sum": stats["score_sum"]})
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
            core.generate(args.out, args.docs, args.vocab, args.updates, args.queries,
                          args.top_k, args.terms, args.seed)
            emit({"ok": True, "docs": args.docs, "vocab": args.vocab, "updates": args.updates,
                  "queries": args.queries, "out": str(args.out)})
            return 0
        if args.command == "search":
            return run_search(core, args)
        return run_bench(core, args)
    except TaskError as exception:
        emit({"ok": False, "error_code": str(exception)})
        return 1
    except (OSError, ValueError, OverflowError) as exception:
        print(f"BAD_REQUEST: {exception}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
