import argparse
import ctypes
import json
import math
import resource
import struct
import sys
import time
from pathlib import Path

MAGIC = b"DFSM0001"
LIB_PATH = Path(__file__).resolve().parent / "libdriftcore.dylib"


class DriftMetrics(ctypes.Structure):
    _fields_ = [
        ("ks", ctypes.c_double),
        ("w1", ctypes.c_double),
        ("psi", ctypes.c_double),
        ("ref_q25", ctypes.c_double),
        ("ref_q50", ctypes.c_double),
        ("ref_q75", ctypes.c_double),
        ("ref_iqr", ctypes.c_double),
        ("cur_q50", ctypes.c_double),
        ("cur_iqr", ctypes.c_double),
    ]


def _load_lib():
    lib = ctypes.CDLL(str(LIB_PATH))
    lib.dc_compare_arrays.argtypes = [
        ctypes.c_int64,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.c_int64,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.c_int,
        ctypes.POINTER(DriftMetrics),
    ]
    lib.dc_compare_arrays.restype = ctypes.c_int
    return lib


def generate_stream(path: Path, rows: int, seed: int, offset: float = 0.0, scale: float = 1.0,
                    weight_scale: float = 1.0, ties: int = 0, shape: str = "normal"):
    st = (seed & 0xFFFFFFFFFFFFFFFF) or 1
    mask = 0xFFFFFFFFFFFFFFFF
    inv = 1.0 / float(1 << 53)
    pack = struct.Struct("<dd").pack

    def nxt():
        nonlocal st
        st = (st * 6364136223846793005 + 1442695040888963407) & mask
        return ((st >> 11) & ((1 << 53) - 1)) * inv

    with open(path, "wb") as fh:
        fh.write(MAGIC)
        fh.write(struct.pack("<q", rows))
        buf = bytearray()
        for _ in range(rows):
            w = (0.2 + 3.0 * nxt()) * weight_scale
            u = nxt() + nxt() + nxt() - 1.5
            if shape == "heavy":
                v = u * 1.8 if nxt() > 0.02 else (u * 25.0)
            elif shape == "bimodal":
                v = (u * 0.6 + 2.0) if nxt() >= 0.5 else (u * 0.6 - 2.0)
            else:
                v = u
            if ties > 0:
                v = math.floor(v * (ties * 0.5)) / float(max(1, ties))
            val = offset + scale * v
            buf += pack(w, val)
            if len(buf) >= 262144:
                fh.write(buf)
                buf.clear()
        if buf:
            fh.write(buf)
    return {"path": str(path), "rows": rows}


def read_stream(path: Path):
    with open(path, "rb") as fh:
        hdr = fh.read(16)
        if len(hdr) != 16 or hdr[:8] != MAGIC:
            raise ValueError("BAD_HEADER")
        rows = struct.unpack("<q", hdr[8:16])[0]
        if rows <= 0:
            raise ValueError("BAD_ROWS")
        raw = fh.read()
        if len(raw) != rows * 16:
            raise ValueError("TRUNCATED")
    unpack = struct.Struct("<dd").unpack_from
    pairs = []
    for i in range(rows):
        w, x = unpack(raw, i * 16)
        pairs.append((x, w))
    pairs.sort(key=lambda t: t[0])
    return rows, [p[1] for p in pairs], [p[0] for p in pairs]


def task_compare(lib, base: Path, task: dict):
    bins = int(task.get("bins", 10))
    if bins < 2 or bins > 256:
        return {"ok": False, "error": "BAD_BINS"}
    np, pw, px = read_stream(base / task["ref"])
    nq, qw, qx = read_stream(base / task["cur"])
    c_pw = (ctypes.c_double * np)(*pw)
    c_px = (ctypes.c_double * np)(*px)
    c_qw = (ctypes.c_double * nq)(*qw)
    c_qx = (ctypes.c_double * nq)(*qx)
    m = DriftMetrics()
    rc = lib.dc_compare_arrays(np, c_pw, c_px, nq, c_qw, c_qx, bins, ctypes.byref(m))
    if rc != 0:
        return {"ok": False, "error": "COMPARE_FAIL"}
    vals = [m.ks, m.w1, m.psi, m.ref_q25, m.ref_q50, m.ref_q75, m.ref_iqr, m.cur_q50, m.cur_iqr]
    if not all(math.isfinite(v) for v in vals):
        return {"ok": False, "error": "NOT_FINITE"}
    return {
        "ok": True,
        "ref_rows": np,
        "cur_rows": nq,
        "ks": m.ks,
        "w1": m.w1,
        "psi": m.psi,
        "ref_q25": m.ref_q25,
        "ref_q50": m.ref_q50,
        "ref_q75": m.ref_q75,
        "ref_iqr": m.ref_iqr,
        "cur_q50": m.cur_q50,
        "cur_iqr": m.cur_iqr,
    }


def run_audit(spec_path: Path):
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = spec_path.resolve().parent
    lib = _load_lib()
    out = []
    any_fail = False
    for task in spec.get("tasks", []):
        try:
            if task.get("op") == "compare":
                r = task_compare(lib, base, task)
            else:
                r = {"ok": False, "error": "UNKNOWN_OP"}
        except Exception as exc:
            r = {"ok": False, "error": str(exc)}
        if not r.get("ok"):
            any_fail = True
        out.append(r)
    print(json.dumps({"name": spec.get("name", ""), "tasks": out}, ensure_ascii=False))
    return 1 if any_fail else 0


def run_bench(rows: int):
    root = Path(__file__).resolve().parent
    p_ref = root / "bench_ref.bin"
    p_cur = root / "bench_cur.bin"
    generate_stream(p_ref, rows, seed=101, offset=1e9, scale=2.0, weight_scale=1.0, ties=20, shape="normal")
    generate_stream(p_cur, rows, seed=202, offset=1e9, scale=2.0, weight_scale=1.0, ties=20, shape="bimodal")
    lib = _load_lib()
    t0 = time.perf_counter()
    r1 = task_compare(lib, root, {"op": "compare", "ref": p_ref.name, "cur": p_cur.name, "bins": 10})
    r2 = task_compare(lib, root, {"op": "compare", "ref": p_cur.name, "cur": p_ref.name, "bins": 10})
    r3 = task_compare(lib, root, {"op": "compare", "ref": p_ref.name, "cur": p_cur.name, "bins": 20})
    r4 = task_compare(lib, root, {"op": "compare", "ref": p_ref.name, "cur": p_cur.name, "bins": 30})
    dt = time.perf_counter() - t0
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps({
        "rows": rows,
        "seconds": round(dt, 4),
        "max_rss": rss,
        "ks_pq": r1.get("ks"),
        "ks_qp": r2.get("ks"),
        "w1": r1.get("w1"),
        "psi10": r1.get("psi"),
        "psi30": r4.get("psi"),
    }, ensure_ascii=False))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="driftstat")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_gen = sub.add_parser("gen")
    p_gen.add_argument("out")
    p_gen.add_argument("--rows", type=int, required=True)
    p_gen.add_argument("--seed", type=int, default=1)
    p_gen.add_argument("--offset", type=float, default=0.0)
    p_gen.add_argument("--scale", type=float, default=1.0)
    p_gen.add_argument("--weight-scale", type=float, default=1.0)
    p_gen.add_argument("--ties", type=int, default=0)
    p_gen.add_argument("--shape", choices=["normal", "heavy", "bimodal"], default="normal")

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("spec")

    p_ben = sub.add_parser("bench")
    p_ben.add_argument("--rows", type=int, default=400000)

    args = ap.parse_args(argv)
    if args.cmd == "gen":
        info = generate_stream(
            Path(args.out), args.rows, args.seed, args.offset, args.scale,
            args.weight_scale, args.ties, args.shape,
        )
        print(json.dumps(info, ensure_ascii=False))
        return 0
    if args.cmd == "audit":
        return run_audit(Path(args.spec))
    if args.cmd == "bench":
        return run_bench(args.rows)
    return 2


if __name__ == "__main__":
    sys.exit(main())
