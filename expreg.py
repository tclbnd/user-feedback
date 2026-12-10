from array import array
import argparse, ctypes, json, os, resource, struct, sys, time

H, R0, R1, M = struct.Struct("<8sQQ"), struct.Struct("<ddd"), struct.Struct("<ddQ"), b"EXPR01\0\0"
_SIZE_MAX = (1 << (8 * ctypes.sizeof(ctypes.c_size_t))) - 1


class _R(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint64), ("positive", ctypes.c_uint64), ("flags", ctypes.c_uint32),
                ("tau", ctypes.c_double), ("slope", ctypes.c_double), ("intercept", ctypes.c_double),
                ("expectile_loss", ctypes.c_double), ("pseudo_r2", ctypes.c_double), ("upper_weight_share", ctypes.c_double)]

_L = ctypes.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)), "libexp.dylib" if sys.platform == "darwin" else "libexp.so"))
_L.exp_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_double, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.exp_file.argtypes = [ctypes.c_char_p, ctypes.c_double, ctypes.c_size_t, ctypes.POINTER(_R)]


def _check_tau(tau):
    if isinstance(tau, bool) or not isinstance(tau, (int, float)):
        raise ValueError("tau must be a real number")
    t = float(tau)
    if not math_finite(t) or not (0.0 < t < 1.0):
        raise ValueError("tau must be a finite number strictly inside (0, 1)")
    return t


def _check_shard(shard_rows):
    if isinstance(shard_rows, bool) or not isinstance(shard_rows, int):
        raise ValueError("shard_rows must be a positive integer")
    if shard_rows <= 0:
        raise ValueError("shard_rows must be a positive integer")
    return shard_rows if shard_rows < _SIZE_MAX else _SIZE_MAX


def math_finite(v):
    return v == v and v not in (float("inf"), float("-inf"))


def _fmt(rc, r):
    if rc == 2:
        raise OSError("io error while reading regression data")
    if rc == 3:
        raise ValueError("result statistic exceeds finite double precision")
    if rc:
        raise ValueError("invalid regression input")
    return dict(ok=True, n=r.n, positive=r.positive, tau=r.tau, slope=r.slope, intercept=r.intercept,
                expectile_loss=r.expectile_loss, pseudo_r2=r.pseudo_r2 if (r.flags & 1) else None,
                upper_weight_share=r.upper_weight_share)


def audit(rows, *, tau=0.9, shard_rows=4096):
    t = _check_tau(tau)
    shard = _check_shard(shard_rows)
    if isinstance(rows, array) and rows.typecode == "d":
        a = rows
    else:
        try:
            materialized = list(rows)
        except TypeError as exc:
            raise ValueError("rows must be a finite numeric sequence") from exc
        if any(isinstance(v, bool) for v in materialized):
            raise ValueError("boolean values are not valid records")
        if any(isinstance(v, str) for v in materialized):
            raise ValueError("string values are not valid records")
        try:
            a = array("d", materialized)
        except (TypeError, ValueError) as exc:
            raise ValueError("rows must contain finite numeric triples") from exc
    if len(a) % 3:
        raise ValueError("flat rows must contain whole (x, y, weight) triples")
    r = _R()
    rc = _L.exp_flat((ctypes.c_double * len(a)).from_buffer(a), len(a) // 3, t, shard, ctypes.byref(r))
    return _fmt(rc, r)


def audit_file(path, *, tau=0.9, shard_rows=4096):
    t = _check_tau(tau)
    shard = _check_shard(shard_rows)
    r = _R()
    rc = _L.exp_file(os.fsencode(path), t, shard, ctypes.byref(r))
    return _fmt(rc, r)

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
        if a.cmd == "gen":
            generate(a.path, a.rows, a.layout); out = {"ok": True, "n": a.rows}
        else:
            tau = _parse_tau(a.tau)
            shard = _parse_shard(a.shard_rows)
            t0 = time.perf_counter(); out = audit_file(a.path, tau=tau, shard_rows=shard)
            if a.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(seconds=time.perf_counter() - t0, rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(out)); return 0
    except (ValueError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)})); return 1


def _parse_tau(text):
    try:
        return _check_tau(float(text))
    except ValueError as exc:
        raise ValueError("invalid --tau: %s" % text) from exc


def _parse_shard(text):
    try:
        value = int(text)
    except ValueError as exc:
        raise ValueError("invalid --shard-rows: %s" % text) from exc
    try:
        return _check_shard(value)
    except ValueError as exc:
        raise ValueError("invalid --shard-rows: %s" % text) from exc


if __name__ == "__main__": sys.exit(main())
