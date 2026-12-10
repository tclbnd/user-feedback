from array import array
import argparse
import ctypes
import json
import os
import resource
import struct
import sys
import time

H, R0, R1, M = (
    struct.Struct("<8sQQ"),
    struct.Struct("<ddd"),
    struct.Struct("<ddQ"),
    b"RKCR01\0\0",
)
U64_MAX = (1 << 64) - 1


class _R(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("unique_pairs", ctypes.c_uint64),
        ("effective_weight", ctypes.c_double),
        ("rho", ctypes.c_double),
        ("somers_d", ctypes.c_double),
        ("tie_correction_x", ctypes.c_double),
        ("tie_correction_y", ctypes.c_double),
        ("has_rho", ctypes.c_int),
        ("has_somers_d", ctypes.c_int),
    ]


_L = ctypes.CDLL(
    os.path.join(
        os.path.dirname(os.path.realpath(__file__)),
        "librankcorr.dylib" if sys.platform == "darwin" else "librankcorr.so",
    )
)
_L.rankcorr_flat.argtypes = [
    ctypes.POINTER(ctypes.c_double),
    ctypes.c_size_t,
    ctypes.c_size_t,
    ctypes.POINTER(_R),
]
_L.rankcorr_flat.restype = ctypes.c_int
_L.rankcorr_file.argtypes = [
    ctypes.c_char_p,
    ctypes.c_size_t,
    ctypes.POINTER(_R),
]
_L.rankcorr_file.restype = ctypes.c_int


def _fmt(rc, r):
    if rc == 2:
        raise OSError("io error while reading sample")
    if rc == 3:
        raise ValueError("numeric range exceeded (weight overflow or count > 2**53)")
    if rc:
        raise ValueError("invalid sample input")
    return dict(
        ok=True,
        n=r.n,
        positive=r.positive,
        unique_pairs=r.unique_pairs,
        effective_weight=r.effective_weight,
        rho=r.rho if r.has_rho else None,
        somers_d=r.somers_d if r.has_somers_d else None,
        tie_correction_x=r.tie_correction_x,
        tie_correction_y=r.tie_correction_y,
    )


def _check_shard(shard_rows):
    if isinstance(shard_rows, bool) or not isinstance(shard_rows, int):
        raise ValueError("shard_rows must be a positive int (bool and str rejected)")
    if shard_rows <= 0:
        raise ValueError("shard_rows must be a positive integer")
    if shard_rows > U64_MAX:
        return U64_MAX  # oversized shards clamp to the whole sample
    return shard_rows


def _to_double_array(rows):
    if isinstance(rows, array):
        if rows.typecode != "d":
            raise ValueError("array input must use typecode 'd'")
        a = rows
    else:
        if isinstance(rows, (str, bytes, bool)):
            raise ValueError("rows must be a flat numeric sequence of (x, y, weight)")
        if isinstance(rows, (list, tuple)) and any(isinstance(v, bool) for v in rows):
            raise ValueError("bool values are not accepted")
        try:
            a = array("d", rows)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "rows must be a flat numeric sequence of (x, y, weight)"
            ) from exc
    if len(a) % 3 != 0:
        raise ValueError("flat row sequence length must be a multiple of 3")
    return a


def audit(rows, *, shard_rows=4096):
    shard = _check_shard(shard_rows)
    a = _to_double_array(rows)
    if len(a) == 0:
        raise ValueError("at least one record is required")
    r = _R()
    buf = (ctypes.c_double * len(a)).from_buffer(a)
    rc = _L.rankcorr_flat(buf, len(a) // 3, shard, ctypes.byref(r))
    return _fmt(rc, r)


def audit_file(path, *, shard_rows=4096):
    if isinstance(path, bytes):
        p = path
    elif isinstance(path, str) or hasattr(path, "__fspath__"):
        p = os.fspath(path)
        if isinstance(p, str):
            p = os.fsencode(p)
    else:
        raise ValueError("path must be a path-like object")
    shard = _check_shard(shard_rows)
    r = _R()
    rc = _L.rankcorr_file(p, shard, ctypes.byref(r))
    return _fmt(rc, r)


def generate(path, count, layout=0):
    if layout not in (0, 1):
        raise ValueError("layout must be 0 or 1")
    rec, s = (R0 if layout == 0 else R1), 188
    with open(path, "wb") as f:
        f.write(H.pack(M, count, layout))
        for _ in range(count):
            s = (1103515245 * s + 12345) & 0x7FFFFFFF
            xb = ((s >> 7) % 1024) - 512
            s = (1103515245 * s + 12345) & 0x7FFFFFFF
            ns = ((s >> 8) % 768) - 384
            yb = (xb // 2) + (ns // 2)
            rw = 1 + ((s >> 20) % 29)
            f.write(rec.pack(xb / 64.0, yb / 64.0, rw if layout else rw / 8.0))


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
            try:
                shard = int(a.shard_rows)
            except (TypeError, ValueError):
                raise ValueError("invalid --shard-rows")
            t0 = time.perf_counter()
            out = audit_file(a.path, shard_rows=shard)
            if a.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(
                    seconds=time.perf_counter() - t0,
                    rss_bytes=rss if sys.platform == "darwin" else rss * 1024,
                )
        print(json.dumps(out))
        return 0
    except (ValueError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())

