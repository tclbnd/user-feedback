from array import array
import argparse, ctypes, json, operator, os, resource, struct, sys, time

H, R0, R1, M = struct.Struct("<8sQQ"), struct.Struct("<dd"), struct.Struct("<dQ"), b"LMOM01\0\0"
class _R(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint64), ("positive", ctypes.c_uint64), ("flags", ctypes.c_uint32),
                ("l1", ctypes.c_double), ("l2", ctypes.c_double), ("l_skew", ctypes.c_double), ("l_kurt", ctypes.c_double)]

_L = ctypes.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)), "liblmoments.dylib" if sys.platform == "darwin" else "liblmoments.so"))
_L.lmom_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.lmom_flat.restype = ctypes.c_int
_L.lmom_file.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.lmom_file.restype = ctypes.c_int

def _fmt(rc, r):
    if rc == 2: raise OSError("io error")
    if rc == 3: raise ValueError("l1/l2 out of finite range")
    if rc: raise ValueError("invalid input")
    ok = bool(r.flags & 1)
    return dict(ok=True, n=r.n, positive=r.positive, l1=r.l1, l2=r.l2, l_skew=r.l_skew if ok else None, l_kurt=r.l_kurt if ok else None)

def _shard_rows(v):
    if isinstance(v, bool): raise ValueError("shard_rows must be a positive integer")
    try: k = operator.index(v)
    except TypeError: raise ValueError("shard_rows must be a positive integer") from None
    if not 1 <= k <= (1 << 63) - 1: raise ValueError("shard_rows must be a positive integer")
    return k

def _coerce(rows):
    if isinstance(rows, array) and rows.typecode == "d": return rows
    try: it = iter(rows)
    except TypeError: raise ValueError("rows must be an iterable of real numbers") from None
    a = array("d")
    append = a.append
    for v in it:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("rows must contain only real numbers")
        append(v)
    return a

def audit(rows, *, shard_rows=4096):
    sr = _shard_rows(shard_rows)
    a = _coerce(rows)
    if len(a) % 2: raise ValueError("rows must alternate value, weight")
    if not len(a): raise ValueError("invalid input")
    r = _R()
    return _fmt(_L.lmom_flat((ctypes.c_double * len(a)).from_buffer(a), len(a) // 2, sr, ctypes.byref(r)), r)

def audit_file(path, *, shard_rows=4096):
    r = _R()
    return _fmt(_L.lmom_file(os.fsencode(path), _shard_rows(shard_rows), ctypes.byref(r)), r)

def generate(path, count, layout=0):
    if layout not in (0, 1): raise ValueError("layout must be 0 or 1")
    rec, s = (R0 if layout == 0 else R1), 125
    with open(path, "wb") as f:
        f.write(H.pack(M, count, layout))
        for _ in range(count):
            s = (1103515245 * s + 12345) & 0x7FFFFFFF
            u = ((s >> 7) % 16384) / 16384.0
            f.write(rec.pack(u * u * 12.0 - 2.5 + (((s >> 19) % 512) - 256) / 256.0, 1 + (s >> 11) % 29 if layout else (1 + (s >> 11) % 29) / 8.0))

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
