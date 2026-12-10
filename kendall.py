from array import array
import argparse, ctypes, json, math, os, resource, struct, sys, time

H, R0, R1, M = struct.Struct("<8sQQ"), struct.Struct("<ddd"), struct.Struct("<ddQ"), b"KTAU01\0\0"

class _R(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint64), ("positive", ctypes.c_uint64), ("unique_pairs", ctypes.c_uint64),
                ("flags", ctypes.c_uint32), ("tau_b", ctypes.c_double), ("somers_d", ctypes.c_double),
                ("concordant_share", ctypes.c_double), ("discordant_share", ctypes.c_double)]

_L = ctypes.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)), "libktau.dylib" if sys.platform == "darwin" else "libktau.so"))
_L.ktau_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.ktau_flat.restype = ctypes.c_int
_L.ktau_file.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.ktau_file.restype = ctypes.c_int

_SIZE_MAX = (1 << (8 * ctypes.sizeof(ctypes.c_size_t))) - 1

def _shard_rows(v):
    if isinstance(v, bool):
        raise ValueError("invalid shard_rows")
    if isinstance(v, int):
        k = v
    elif isinstance(v, float) and math.isfinite(v) and v.is_integer():
        k = int(v)
    else:
        raise ValueError("invalid shard_rows")
    if k < 1:
        raise ValueError("invalid shard_rows")
    return min(k, _SIZE_MAX)

def _fmt(rc, r):
    if rc == 2: raise OSError("io")
    if rc: raise ValueError("invalid")
    return dict(ok=True, n=r.n, positive=r.positive, unique_pairs=r.unique_pairs,
                tau_b=r.tau_b if (r.flags & 1) else None, somers_d=r.somers_d if (r.flags & 2) else None,
                concordant_share=r.concordant_share, discordant_share=r.discordant_share)

def _coerce(rows):
    if isinstance(rows, array) and rows.typecode == "d":
        return rows
    a, chunk = array("d"), []
    try:
        for v in rows:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError("invalid")
            chunk.append(v)
            if len(chunk) >= 16384:
                a.extend(chunk)
                del chunk[:]
        a.extend(chunk)
    except (TypeError, OverflowError):
        raise ValueError("invalid") from None
    return a

def audit(rows, *, shard_rows=4096):
    sr = _shard_rows(shard_rows)
    a = _coerce(rows)
    if len(a) % 3 or not len(a):
        raise ValueError("invalid")
    r = _R()
    buf = (ctypes.c_double * len(a)).from_buffer(a)
    return _fmt(_L.ktau_flat(buf, len(a) // 3, sr, ctypes.byref(r)), r)

def audit_file(path, *, shard_rows=4096):
    sr = _shard_rows(shard_rows)
    r = _R()
    return _fmt(_L.ktau_file(os.fsencode(path), sr, ctypes.byref(r)), r)

def generate(path, count, layout=0):
    rec, s = (R0 if layout == 0 else R1), 167
    with open(path, "wb") as f:
        f.write(H.pack(M, count, layout))
        for _ in range(count):
            s = (1103515245 * s + 12345) & 0x7FFFFFFF
            xb, ns = ((s >> 7) % 8192) - 4096, ((s >> 19) % 1024) - 512
            f.write(rec.pack(xb / 512.0, ((xb // 2) + ns * 3) / 512.0, 1 + (s >> 11) % 29 if layout else (1 + (s >> 11) % 29) / 8.0))

def main():
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    g = sp.add_parser("gen"); g.add_argument("path"); g.add_argument("--rows", type=int, default=500_000); g.add_argument("--layout", type=int, default=0)
    for nm in ("audit", "bench"):
        p = sp.add_parser(nm); p.add_argument("path"); p.add_argument("--shard-rows", default="4096")
    a = ap.parse_args()
    try:
        if a.cmd == "gen": generate(a.path, a.rows, a.layout); out = {"ok": True, "n": a.rows}
        else:
            t0 = time.perf_counter(); out = audit_file(a.path, shard_rows=int(a.shard_rows))
            if a.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(seconds=time.perf_counter() - t0, rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(out)); return 0
    except (ValueError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)})); return 1

if __name__ == "__main__": sys.exit(main())
