from array import array
import argparse, ctypes, json, os, resource, struct, sys, time

H, R0, R1, M = struct.Struct("<8sQQ"), struct.Struct("<ddd"), struct.Struct("<ddQ"), b"DCMP01\0\0"


class _R(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("unique_points", ctypes.c_uint64),
        ("weight_0", ctypes.c_double),
        ("weight_1", ctypes.c_double),
        ("ks_stat", ctypes.c_double),
        ("ks_at", ctypes.c_double),
        ("ks_signed", ctypes.c_double),
        ("w1_distance", ctypes.c_double),
        ("w1_normalized", ctypes.c_double),
    ]


_L = ctypes.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)), "libdistcmp.dylib" if sys.platform == "darwin" else "libdistcmp.so"))
_L.distcmp_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_size_t, ctypes.POINTER(_R)]


def _fmt(rc, r):
    if rc == 2:
        raise OSError("io")
    if rc:
        raise ValueError("invalid")
    return dict(
        ok=True,
        n=r.n,
        positive=r.positive,
        unique_points=r.unique_points,
        weight_0=r.weight_0,
        weight_1=r.weight_1,
        ks_stat=r.ks_stat,
        ks_at=r.ks_at,
        ks_signed=r.ks_signed,
        w1_distance=r.w1_distance,
        w1_normalized=r.w1_normalized,
    )


def audit(rows, *, shard_rows=4096):
    a = rows if isinstance(rows, array) and rows.typecode == "d" else array("d", rows)
    r = _R()
    return _fmt(_L.distcmp_flat((ctypes.c_double * len(a)).from_buffer(a), len(a) // 3, int(shard_rows), ctypes.byref(r)), r)


def audit_file(path, *, shard_rows=4096):
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) < 24 or raw[:8] != M:
        raise ValueError("invalid")
    _, n, _ = H.unpack_from(raw, 0)
    if len(raw) < 24 + 24 * n:
        raise ValueError("invalid")
    return audit([v for i in range(n) for v in R0.unpack_from(raw, 24 + 24 * i)], shard_rows=shard_rows)


def generate(path, count, layout=0):
    rec, s = (R0 if layout == 0 else R1), 194
    with open(path, "wb") as f:
        f.write(H.pack(M, count, layout))
        for i in range(count):
            s = (1103515245 * s + 12345) & 0x7FFFFFFF
            grp = 0 if i == 0 else (1 if i == 1 else ((s >> 25) & 1))
            base_bin = ((s >> 7) % 8192) - 4096
            val = (base_bin + (768 if grp == 1 else 0)) / 512.0
            span = 29 if grp == 0 else 23
            raw_w = 1 + ((s >> 11) % span)
            f.write(rec.pack(val, raw_w / 8.0, grp if layout == 1 else float(grp)))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    g = sp.add_parser("gen")
    g.add_argument("path")
    g.add_argument("--rows", type=int, default=500_000)
    g.add_argument("--layout", type=int, default=0)
    for nm in ("audit", "bench"):
        p = sp.add_parser(nm)
        p.add_argument("path")
        p.add_argument("--shard-rows", default="4096")
    a = ap.parse_args()
    try:
        if a.cmd == "gen":
            generate(a.path, a.rows, a.layout)
            out = {"ok": True, "n": a.rows}
        else:
            t0 = time.perf_counter()
            out = audit_file(a.path, shard_rows=int(a.shard_rows))
            if a.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(seconds=time.perf_counter() - t0, rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(out))
        return 0
    except (ValueError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
