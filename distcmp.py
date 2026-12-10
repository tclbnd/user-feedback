from array import array
import argparse
import ctypes
import json
import math
import os
import resource
import struct
import sys
import time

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


_L = ctypes.CDLL(os.path.join(os.path.dirname(os.path.realpath(__file__)),
                             "libdistcmp.dylib" if sys.platform == "darwin" else "libdistcmp.so"))
_L.distcmp_flat.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t,
                            ctypes.c_size_t, ctypes.POINTER(_R)]
_L.distcmp_flat.restype = ctypes.c_int
_L.distcmp_file.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(_R)]
_L.distcmp_file.restype = ctypes.c_int

_SIZE_MAX = ctypes.c_size_t(-1).value


def _shard_argument(shard_rows):
    # The C ABI uses size_t.  Values larger than the address-space limit are
    # still valid positive shard hints; clamping them to SIZE_MAX preserves the
    # API contract because shard size only controls validation chunks.
    if isinstance(shard_rows, bool) or not isinstance(shard_rows, int):
        raise ValueError("shard_rows must be a positive integer")
    if shard_rows <= 0:
        raise ValueError("shard_rows must be a positive integer")
    return min(shard_rows, _SIZE_MAX)


def _as_number(value, label):
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number, not bool")
    if isinstance(value, int):
        try:
            return float(value)
        except OverflowError:
            raise ValueError(f"{label} is outside the finite binary64 range") from None
    if isinstance(value, float):
        return value
    raise ValueError(f"{label} has an unsupported numeric type: {type(value).__name__}")


def _checked_value(value):
    y = _as_number(value, "value")
    if not math.isfinite(y):
        raise ValueError("value must be finite")
    return 0.0 if y == 0.0 else y  # collapse -0.0 to +0.0


def _checked_weight(value):
    y = _as_number(value, "weight")
    if not math.isfinite(y) or y < 0.0:
        raise ValueError("weight must be finite and non-negative")
    return y


def _checked_group(value):
    y = _as_number(value, "group")
    if not math.isfinite(y) or (y != 0.0 and y != 1.0):
        raise ValueError("group must be exactly 0 or 1")
    return 0.0 if y == 0.0 else 1.0


def _append_triple(out, record):
    if isinstance(record, (str, bytes, bytearray, memoryview)):
        raise ValueError("each record must be a (value, weight, group) triple")
    try:
        parts = list(record)
    except TypeError:
        raise ValueError("each record must be a (value, weight, group) triple") from None
    if len(parts) != 3:
        raise ValueError("each record must contain exactly value, weight and group")
    out.append(_checked_value(parts[0]))
    out.append(_checked_weight(parts[1]))
    out.append(_checked_group(parts[2]))


def _to_flat_array(rows):
    if isinstance(rows, array):
        if rows.typecode == "d":
            flat = rows
        else:
            try:
                flat = array("d", rows)
            except (TypeError, OverflowError, ValueError):
                raise ValueError("rows array must contain numeric values") from None
        if len(flat) % 3 != 0:
            raise ValueError("flat rows length must be a multiple of 3")
        return flat

    if isinstance(rows, bool) or rows is None or isinstance(rows, (str, bytes, bytearray, memoryview)):
        raise ValueError("rows must be a numeric sequence, array('d'), or iterator of triples")

    try:
        iterator = iter(rows)
    except TypeError:
        raise ValueError("rows must be an iterable of flat triples or (value, weight, group) records") from None

    try:
        first = next(iterator)
    except StopIteration:
        raise ValueError("rows must contain at least one record")

    flat = array("d")

    # A first tuple/list/array is a complete nested record.  A scalar first
    # element starts a flattened [value, weight, group, ...] stream.
    if isinstance(first, (tuple, list, array)):
        _append_triple(flat, first)
        for record in iterator:
            _append_triple(flat, record)
        return flat

    buffer = [_checked_value(first)]
    for item in iterator:
        position = len(buffer)
        if position == 1:
            checked = _checked_weight(item)
        elif position == 2:
            checked = _checked_group(item)
        else:
            checked = _checked_value(item)
        buffer.append(checked)
        if len(buffer) == 3:
            flat.extend(buffer)
            buffer.clear()

    if buffer:
        raise ValueError("flat rows length must be a multiple of 3")
    return flat


def _format_result(rc, result):
    if rc == 3:
        raise OverflowError("distcmp overflow: a weight sum or Wasserstein distance exceeds finite binary64")
    if rc == 2:
        raise OSError("distcmp: input/output error while reading the binary data")
    if rc != 0:
        raise ValueError("distcmp: invalid or malformed input")
    return dict(
        ok=True,
        n=result.n,
        positive=result.positive,
        unique_points=result.unique_points,
        weight_0=result.weight_0,
        weight_1=result.weight_1,
        ks_stat=result.ks_stat,
        ks_at=result.ks_at,
        ks_signed=result.ks_signed,
        w1_distance=result.w1_distance,
        w1_normalized=result.w1_normalized,
    )


# Backward-compatible private helper name from the initial snapshot.
_fmt = _format_result


def audit(rows, *, shard_rows=4096):
    shard = _shard_argument(shard_rows)
    flat = _to_flat_array(rows)
    result = _R()
    buffer = (ctypes.c_double * len(flat)).from_buffer(flat)
    rc = _L.distcmp_flat(buffer, len(flat) // 3, shard, ctypes.byref(result))
    return _format_result(rc, result)


def audit_file(path, *, shard_rows=4096):
    shard = _shard_argument(shard_rows)
    if isinstance(path, bool) or not isinstance(path, (str, bytes, os.PathLike)):
        raise ValueError("path must be a string, bytes, or os.PathLike object")
    if isinstance(path, os.PathLike):
        path = os.fspath(path)
    path_bytes = os.fsencode(path)

    result = _R()
    # The C implementation maps the file with mmap, validates the exact
    # header/length and scans the mapped records in shard-sized chunks.
    rc = _L.distcmp_file(path_bytes, shard, ctypes.byref(result))
    return _format_result(rc, result)


def generate(path, count, layout=0):
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        raise ValueError("rows must be a positive integer")
    if layout not in (0, 1):
        raise ValueError("layout must be 0 or 1")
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
    args = ap.parse_args()
    try:
        if args.cmd == "gen":
            generate(args.path, args.rows, args.layout)
            out = {"ok": True, "n": args.rows}
        else:
            t0 = time.perf_counter()
            out = audit_file(args.path, shard_rows=int(args.shard_rows))
            if args.cmd == "bench":
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                out.update(seconds=time.perf_counter() - t0,
                           rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
        print(json.dumps(out))
        return 0
    except (ValueError, OverflowError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e) or type(e).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
