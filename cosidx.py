"""Generate and search immutable sparse vector snapshots with an ordered update log."""
import argparse
import ctypes as C
import json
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


class Stats(C.Structure):
    _fields_ = [(name, U64) for name in
                ("docs", "active", "postings", "returned", "scored", "pruned")]


class Result(C.Structure):
    _fields_ = [
        ("doc_ids", C.POINTER(U32)),
        ("scores", C.POINTER(C.c_double)),
        ("offsets", C.POINTER(C.c_size_t)),
        ("query_count", C.c_size_t),
        ("slot_count", C.c_size_t),
        ("stats", Stats),
    ]


LIB.cos_search.argtypes = [C.c_char_p, C.c_char_p, C.c_char_p, C.POINTER(C.POINTER(Result))]
LIB.cos_search.restype = C.c_int
LIB.cos_result_free.argtypes = [C.POINTER(Result)]
LIB.cos_result_free.restype = None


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


def search(corpus, updates, queries):
    """Exact cosine ranking with ordered updates and joint attribute filtering.

    All heavy work (mmap parsing, update replay, inverted index, scoring and
    stable ranking) runs in the native core; Python only materializes the rows.
    """
    start = time.perf_counter()
    handle = C.POINTER(Result)()
    check(LIB.cos_search(os.fsencode(corpus),
                         os.fsencode(updates) if updates else None,
                         os.fsencode(queries), C.byref(handle)))
    try:
        ref = handle.contents
        offsets = [ref.offsets[i] for i in range(ref.query_count + 1)]
        rows = [
            [(int(ref.doc_ids[j]), float(ref.scores[j]))
             for j in range(offsets[i], offsets[i + 1])]
            for i in range(ref.query_count)
        ]
        stats = ref.stats
        summary = dict(
            ok=True,
            docs=stats.docs,
            active=stats.active,
            postings=stats.postings,
            scored=stats.scored,
            pruned=stats.pruned,
            returned=stats.returned,
            queries=ref.query_count,
        )
    finally:
        LIB.cos_result_free(handle)
    summary["seconds"] = time.perf_counter() - start
    summary["results"] = rows
    return summary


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
