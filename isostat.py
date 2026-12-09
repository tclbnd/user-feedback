from array import array
import argparse, ctypes, json, numbers, os, resource, struct, sys, time

H, R0, R1, M = struct.Struct("<8sQQ"), struct.Struct("<ddd"), struct.Struct("<ddQ"), b"ISOR01\0\0"
class _R(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint64), ("positive", ctypes.c_uint64), ("blocks", ctypes.c_uint64),
                ("flags", ctypes.c_uint32), ("rmse", ctypes.c_double), ("r2", ctypes.c_double),
                ("fit_min", ctypes.c_double), ("fit_max", ctypes.c_double)]

_L = ctypes.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)), "libiso.dylib" if sys.platform == "darwin" else "libiso.so"))
_L.iso_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.iso_file.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(_R)]

def _check_shard(shard_rows):
    if isinstance(shard_rows, bool) or not isinstance(shard_rows, int) or shard_rows <= 0:
        raise ValueError("shard_rows must be a positive integer")
    return shard_rows

def _fmt(rc, r):
    if rc == 2: raise OSError("io error while reading input")
    if rc == 3: raise ValueError("result exceeds the finite double range")
    if rc: raise ValueError("invalid input")
    return dict(ok=True, n=r.n, positive=r.positive, blocks=r.blocks, rmse=r.rmse,
                r2=r.r2 if (r.flags & 1) else None, fit_min=r.fit_min, fit_max=r.fit_max)

def _coerce(rows):
    if isinstance(rows, array) and rows.typecode == "d":
        a = rows
    else:
        def checked(it):
            for v in it:
                if isinstance(v, bool) or not isinstance(v, numbers.Real):
                    raise ValueError("rows must contain only finite real numbers")
                yield v
        try:
            a = array("d", checked(rows))
        except (TypeError, OverflowError, ValueError) as e:
            raise ValueError("invalid rows: %s" % e)
    if len(a) % 3:
        raise ValueError("flat rows must contain a multiple of 3 values")
    return a

def audit(rows, *, shard_rows=4096):
    shard = _check_shard(shard_rows)
    a = _coerce(rows)
    r = _R()
    rc = _L.iso_flat((ctypes.c_double * len(a)).from_buffer(a), len(a) // 3, shard, ctypes.byref(r))
    return _fmt(rc, r)

def audit_file(path, *, shard_rows=4096):
    shard = _check_shard(shard_rows)
    if isinstance(path, bytes):
        p = path
    elif isinstance(path, os.PathLike):
        p = os.fsencode(path)
    elif isinstance(path, str):
        p = os.fsencode(path)
    else:
        raise ValueError("path must be a string or PathLike")
    r = _R()
    return _fmt(_L.iso_file(p, shard, ctypes.byref(r)), r)

def generate(path, count, layout=0):
    if layout not in (0, 1):
        raise ValueError("layout must be 0 or 1")
    if not isinstance(count, int) or count < 0:
        raise ValueError("rows must be a non-negative integer")
    rec, s = (R0 if layout == 0 else R1), 140
    with open(path, "wb") as f:
        f.write(H.pack(M, count, layout))
        for _ in range(count):
            s = (1103515245 * s + 12345) & 0x7FFFFFFF
            x = (((s >> 7) % 16384) - 8192) / 1024.0
            y = 0.8 * x + (((s >> 19) % 2048) - 1024) / 512.0
            f.write(rec.pack(x, y, 1 + (s >> 11) % 29 if layout else (1 + (s >> 11) % 29) / 8.0))

def main():
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    g = sp.add_parser("gen"); g.add_argument("path"); g.add_argument("--rows", type=int, default=500_000); g.add_argument("--layout", type=int, default=0)
    for nm in ("audit", "bench"):
        p = sp.add_parser(nm); p.add_argument("path"); p.add_argument("--shard-rows", default="4096")
    a = ap.parse_args()
    try:
        if a.cmd == "gen":
            generate(a.path, a.rows, a.layout); out = {"ok": True, "n": a.rows}
        else:
            shard = _check_shard(int(a.shard_rows))
            t0 = time.perf_counter(); out = audit_file(a.path, shard_rows=shard)
            if a.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(seconds=time.perf_counter() - t0, rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(out)); return 0
    except (ValueError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)})); return 1

if __name__ == "__main__": sys.exit(main())
