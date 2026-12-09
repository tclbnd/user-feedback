from array import array
import argparse, ctypes, json, os, resource, struct, sys, time

H, R0, R1, M = struct.Struct("<8sQQ"), struct.Struct("<ddd"), struct.Struct("<ddQ"), b"EXPR01\0\0"
class _R(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint64), ("positive", ctypes.c_uint64), ("flags", ctypes.c_uint32),
                ("tau", ctypes.c_double), ("slope", ctypes.c_double), ("intercept", ctypes.c_double),
                ("expectile_loss", ctypes.c_double), ("pseudo_r2", ctypes.c_double), ("upper_weight_share", ctypes.c_double)]

_L = ctypes.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)), "libexp.dylib" if sys.platform == "darwin" else "libexp.so"))
_L.exp_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_double, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.exp_file.argtypes = [ctypes.c_char_p, ctypes.c_double, ctypes.c_size_t, ctypes.POINTER(_R)]

def _fmt(rc, r):
    if rc == 2: raise OSError("io")
    if rc: raise ValueError("invalid")
    return dict(ok=True, n=r.n, positive=r.positive, tau=r.tau, slope=r.slope, intercept=r.intercept,
                expectile_loss=r.expectile_loss, pseudo_r2=r.pseudo_r2 if (r.flags & 1) else None,
                upper_weight_share=r.upper_weight_share)

def audit(rows, *, tau=0.9, shard_rows=4096):
    a = rows if isinstance(rows, array) and rows.typecode == "d" else array("d", rows)
    r = _R()
    return _fmt(_L.exp_flat((ctypes.c_double * len(a)).from_buffer(a), len(a) // 3, float(tau), int(shard_rows), ctypes.byref(r)), r)

def audit_file(path, *, tau=0.9, shard_rows=4096):
    r = _R()
    return _fmt(_L.exp_file(os.fsencode(path), float(tau), int(shard_rows), ctypes.byref(r)), r)

def generate(path, count, layout=0):
    rec, s = (R0 if layout == 0 else R1), 157
    with open(path, "wb") as f:
        f.write(H.pack(M, count, layout))
        for _ in range(count):
            s = (1103515245 * s + 12345) & 0x7FFFFFFF
            x = (((s >> 7) % 16384) - 8192) / 1024.0
            u = ((s >> 19) % 2048) / 2048.0
            y = 0.75 * x + 1.5 + (u * u * u - 0.25) * (2.0 + 0.25 * abs(x))
            f.write(rec.pack(x, y, 1 + (s >> 11) % 29 if layout else (1 + (s >> 11) % 29) / 8.0))

def main():
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    g = sp.add_parser("gen"); g.add_argument("path"); g.add_argument("--rows", type=int, default=500_000); g.add_argument("--layout", type=int, default=0)
    for nm in ("audit", "bench"):
        p = sp.add_parser(nm); p.add_argument("path"); p.add_argument("--tau", default="0.9"); p.add_argument("--shard-rows", default="4096")
    a = ap.parse_args()
    try:
        if a.cmd == "gen": generate(a.path, a.rows, a.layout); out = {"ok": True, "n": a.rows}
        else:
            t0 = time.perf_counter(); out = audit_file(a.path, tau=float(a.tau), shard_rows=int(a.shard_rows))
            if a.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(seconds=time.perf_counter() - t0, rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(out)); return 0
    except (ValueError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)})); return 1

if __name__ == "__main__": sys.exit(main())
