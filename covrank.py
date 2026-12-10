import argparse
import ctypes
import json
import math
import os
import resource
import struct
import sys
import time
from pathlib import Path

MAGIC = b"CVMAT001"
LIB_PATH = Path(__file__).resolve().parent / "libcovcore.dylib"


def _load_lib():
    lib = ctypes.CDLL(str(LIB_PATH))
    lib.cv_acc_create.argtypes = [ctypes.c_int]
    lib.cv_acc_create.restype = ctypes.c_void_p
    lib.cv_acc_destroy.argtypes = [ctypes.c_void_p]
    lib.cv_acc_destroy.restype = None
    lib.cv_acc_push.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.POINTER(ctypes.c_double)]
    lib.cv_acc_push.restype = None
    lib.cv_acc_finalize.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.cv_acc_finalize.restype = ctypes.c_int
    lib.cv_symmetric_eigs.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.cv_symmetric_eigs.restype = ctypes.c_int
    lib.cv_mahalanobis_sq.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.cv_mahalanobis_sq.restype = ctypes.c_int
    lib.cv_file_cov.argtypes = [
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.cv_file_cov.restype = ctypes.c_int
    lib.cv_file_spearman.argtypes = [
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_int64),
        ctypes.POINTER(ctypes.c_int64),
    ]
    lib.cv_file_spearman.restype = ctypes.c_int
    return lib


def generate_matrix(path: Path, rows: int, cols: int, seed: int, offset: float = 0.0,
                    scale: float = 1.0, weight_scale: float = 1.0, ties: int = 0):
    state = (seed & 0xFFFFFFFFFFFFFFFF) or 1
    mask = 0xFFFFFFFFFFFFFFFF
    inv = 1.0 / float(1 << 53)
    rec_fmt = "<" + "d" * (cols + 1)
    packer = struct.Struct(rec_fmt).pack

    def nxt():
        nonlocal state
        state = (state * 6364136223846793005 + 1442695040888963407) & mask
        return ((state >> 11) & ((1 << 53) - 1)) * inv

    with open(path, "wb") as fh:
        fh.write(MAGIC)
        fh.write(struct.pack("<qq", rows, cols))
        buf = bytearray()
        for r in range(rows):
            u0 = nxt()
            w = (0.25 + 3.5 * u0) * weight_scale
            lat = (nxt() + nxt() - 1.0) * 1.4
            vals = [w]
            for c in range(cols):
                noise = nxt() + nxt() - 1.0
                drift = 0.65 * (r / max(1, rows)) * (1 if (c % 2 == 0) else -1)
                v = offset + scale * (0.7 * lat + 0.55 * noise + drift + 0.1 * c)
                if ties > 0 and c in (0, 1):
                    bucket = int(math.floor((v - offset) / max(scale, 1e-30) * (ties * 0.25)))
                    bucket = max(-ties, min(ties, bucket))
                    v = offset + scale * (bucket / float(max(1, ties)))
                vals.append(v)
            buf += packer(*vals)
            if len(buf) >= 262144:
                fh.write(buf)
                buf.clear()
        if buf:
            fh.write(buf)
    return {"path": str(path), "rows": rows, "cols": cols}


def read_header(path: Path):
    with open(path, "rb") as fh:
        hdr = fh.read(24)
    if len(hdr) != 24 or hdr[:8] != MAGIC:
        raise ValueError("BAD_HEADER")
    rows, cols = struct.unpack("<qq", hdr[8:24])
    if rows <= 0 or cols <= 0:
        raise ValueError("BAD_SHAPE")
    return rows, cols


def cov_to_corr(cols, cov):
    corr = [[0.0] * cols for _ in range(cols)]
    for i in range(cols):
        vi = cov[i][i]
        for j in range(cols):
            vj = cov[j][j]
            if vi <= 0.0 or vj <= 0.0:
                corr[i][j] = 0.0
            elif i == j:
                corr[i][j] = 1.0
            else:
                r = cov[i][j] / math.sqrt(vi * vj)
                corr[i][j] = max(-1.0, min(1.0, r))
    return corr


def task_cov(lib, base: Path, task: dict):
    path = base / task["path"]
    shards = int(task.get("shards", 1))
    rows, cols = read_header(path)
    wsum = ctypes.c_double(0.0)
    neff = ctypes.c_double(0.0)
    c_mean = (ctypes.c_double * cols)()
    c_cov = (ctypes.c_double * (cols * cols))()
    rc = lib.cv_file_cov(os.fsencode(str(path)), shards,
                         ctypes.byref(wsum), ctypes.byref(neff), c_mean, c_cov)
    if rc != 0:
        return {"ok": False, "error": "DEGENERATE_WEIGHTS"}
    mean = [c_mean[i] for i in range(cols)]
    cov = [[c_cov[i * cols + j] for j in range(cols)] for i in range(cols)]
    mn = ctypes.c_double(0.0)
    mx = ctypes.c_double(0.0)
    rc = lib.cv_symmetric_eigs(cols, c_cov, ctypes.byref(mn), ctypes.byref(mx))
    if rc != 0 or not math.isfinite(mn.value) or not math.isfinite(mx.value):
        return {"ok": False, "error": "EIG_FAIL"}
    corr = cov_to_corr(cols, cov)
    return {
        "ok": True,
        "rows": rows,
        "cols": cols,
        "wsum": wsum.value,
        "neff": neff.value,
        "mean": mean,
        "cov": cov,
        "corr": corr,
        "min_eig": mn.value,
        "max_eig": mx.value,
    }


def task_rank(lib, base: Path, task: dict):
    path = base / task["path"]
    col_a = int(task["col_a"])
    col_b = int(task["col_b"])
    rows, cols = read_header(path)
    if col_a < 0 or col_a >= cols or col_b < 0 or col_b >= cols:
        return {"ok": False, "error": "BAD_COL"}
    rho = ctypes.c_double(0.0)
    ta = ctypes.c_int64(0)
    tb = ctypes.c_int64(0)
    rc = lib.cv_file_spearman(os.fsencode(str(path)), col_a, col_b,
                              ctypes.byref(rho), ctypes.byref(ta), ctypes.byref(tb))
    if rc != 0 or not math.isfinite(rho.value):
        return {"ok": False, "error": "RANK_FAIL"}
    return {
        "ok": True,
        "rows": rows,
        "col_a": col_a,
        "col_b": col_b,
        "spearman": rho.value,
        "ties_a": ta.value,
        "ties_b": tb.value,
    }


def task_maha(lib, base: Path, task: dict):
    path = base / task["path"]
    shards = int(task.get("shards", 1))
    queries = task["queries"]
    rows, cols = read_header(path)
    wsum = ctypes.c_double(0.0)
    neff = ctypes.c_double(0.0)
    c_mean = (ctypes.c_double * cols)()
    c_cov = (ctypes.c_double * (cols * cols))()
    rc = lib.cv_file_cov(os.fsencode(str(path)), shards,
                         ctypes.byref(wsum), ctypes.byref(neff), c_mean, c_cov)
    if rc != 0:
        return {"ok": False, "error": "DEGENERATE_WEIGHTS"}
    nq = len(queries)
    if nq == 0:
        return {"ok": True, "d2": []}
    c_q = (ctypes.c_double * (nq * cols))(*[float(queries[k][j]) for k in range(nq) for j in range(cols)])
    c_out = (ctypes.c_double * nq)()
    rc = lib.cv_mahalanobis_sq(cols, c_mean, c_cov, nq, c_q, c_out)
    if rc != 0:
        return {"ok": False, "error": "MAHA_FAIL"}
    vals = [c_out[k] for k in range(nq)]
    if not all(math.isfinite(v) for v in vals):
        return {"ok": False, "error": "NOT_FINITE"}
    return {"ok": True, "d2": vals}


def run_audit(spec_path: Path):
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = spec_path.resolve().parent
    lib = _load_lib()
    out = []
    any_fail = False
    for task in spec.get("tasks", []):
        op = task.get("op")
        try:
            if op == "cov":
                r = task_cov(lib, base, task)
            elif op == "rank":
                r = task_rank(lib, base, task)
            elif op == "maha":
                r = task_maha(lib, base, task)
            else:
                r = {"ok": False, "error": "UNKNOWN_OP"}
        except Exception as exc:
            r = {"ok": False, "error": str(exc)}
        if not r.get("ok"):
            any_fail = True
        out.append(r)
    print(json.dumps({"name": spec.get("name", ""), "tasks": out}, ensure_ascii=False))
    return 1 if any_fail else 0


def run_bench(rows: int, cols: int):
    target = Path(__file__).resolve().parent / "bench_mat.bin"
    generate_matrix(target, rows, cols, seed=404, offset=1e8, scale=2.0, weight_scale=10.0, ties=16)
    spec_path = Path(__file__).resolve().parent / "bench_spec.json"
    queries = [[1e8 + 0.5 * (j + 1) for j in range(cols)] for _ in range(4)]
    spec = {
        "name": "bench",
        "tasks": [
            {"op": "cov", "path": target.name, "shards": 1},
            {"op": "cov", "path": target.name, "shards": 8},
            {"op": "cov", "path": target.name, "shards": 64},
            {"op": "cov", "path": target.name, "shards": 256},
            {"op": "rank", "path": target.name, "col_a": 0, "col_b": 1},
            {"op": "rank", "path": target.name, "col_a": 2, "col_b": 3},
            {"op": "maha", "path": target.name, "queries": queries, "shards": 16},
        ],
    }
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    lib = _load_lib()
    t0 = time.perf_counter()
    results = []
    for task in spec["tasks"]:
        op = task["op"]
        if op == "cov":
            results.append(task_cov(lib, spec_path.parent, task))
        elif op == "rank":
            results.append(task_rank(lib, spec_path.parent, task))
        else:
            results.append(task_maha(lib, spec_path.parent, task))
    dt = time.perf_counter() - t0
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    try:
        spec_path.unlink()
    except OSError:
        pass
    print(json.dumps({
        "rows": rows,
        "cols": cols,
        "seconds": round(dt, 4),
        "max_rss": rss,
        "cov0_s1": results[0].get("cov", [[None]])[0][0] if results[0].get("ok") else None,
        "cov0_s256": results[3].get("cov", [[None]])[0][0] if results[3].get("ok") else None,
        "spearman": results[4].get("spearman"),
    }, ensure_ascii=False))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="covrank")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_gen = sub.add_parser("gen")
    p_gen.add_argument("out")
    p_gen.add_argument("--rows", type=int, required=True)
    p_gen.add_argument("--cols", type=int, required=True)
    p_gen.add_argument("--seed", type=int, default=1)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)
    p_gen.add_argument("--ties", type=int, default=0)

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("spec")

    p_ben = sub.add_parser("bench")
    p_ben.add_argument("--rows", type=int, default=250000)
    p_ben.add_argument("--cols", type=int, default=12)

    args = ap.parse_args(argv)
    if args.cmd == "gen":
        info = generate_matrix(
            Path(args.out), args.rows, args.cols, args.seed,
            args.offset, args.scale, args.weight_scale, args.ties,
        )
        print(json.dumps(info, ensure_ascii=False))
        return 0
    if args.cmd == "audit":
        return run_audit(Path(args.spec))
    if args.cmd == "bench":
        return run_bench(args.rows, args.cols)
    return 2


if __name__ == "__main__":
    sys.exit(main())
