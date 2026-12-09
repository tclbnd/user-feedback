import argparse
from array import array
import ctypes as c
import json
import math
from pathlib import Path
import random
import resource
import struct
import sys
import tempfile
import time

HEADER = struct.Struct("<8sQQ")
MAGIC = b"MSTA01\0\0"
FIELDS = ("median", "mad", "huber_location", "huber_scale", "outlier_weight_fraction",
          "standard_deviation_ratio", "tukey_location", "tukey_scale")
LIB = Path(__file__).with_name("libmstat." + ("dylib" if sys.platform == "darwin" else "so"))
_LIBRARY = None


def _library():
    # Loading the shared library once keeps repeated audits from paying the
    # mmap/loader cost (and the resident footprint) on every call.
    global _LIBRARY
    if _LIBRARY is None:
        library = c.CDLL(str(LIB.resolve()))
        library.summary.argtypes = [
            c.POINTER(c.c_double), c.c_size_t, c.c_double,
            c.POINTER(c.c_double)]
        _LIBRARY = library
    return _LIBRARY


def _check_params(huber_k, shard_rows):
    # Booleans are explicitly rejected even though they are ints in Python.
    if isinstance(huber_k, bool) or not isinstance(huber_k, (int, float)):
        raise ValueError("invalid huber_k")
    hk = float(huber_k)
    if not math.isfinite(hk) or hk <= 0.0:
        raise ValueError("invalid huber_k")
    if isinstance(shard_rows, bool) or not isinstance(shard_rows, int) or shard_rows < 1:
        raise ValueError("invalid shard_rows")
    return hk


def audit(flat_rows, *, huber_k=1.345, shard_rows=4096):
    k = _check_params(huber_k, shard_rows)
    try:
        data = array("d", flat_rows)
    except (TypeError, OverflowError) as error:
        raise ValueError("invalid sample") from error
    if not data or len(data) % 2:
        raise ValueError("invalid sample")
    if not all(math.isfinite(v) for v in data):
        raise ValueError("invalid sample")
    # Zero-copy pointer into the array's own buffer; the C side never
    # reallocates it, so no second full-sample copy is made.
    ptr = (c.c_double * len(data)).from_buffer(data)
    result = (c.c_double * len(FIELDS))()
    status = _library().summary(ptr, len(data) // 2, k, result)
    if status < 1:
        raise ValueError("invalid sample")
    n = len(data) // 2
    stats = {name: value if math.isfinite(value) else None
             for name, value in zip(FIELDS, result)}
    return dict(ok=True, n=n, positive=status, **stats)


def audit_file(path, *, huber_k=1.345, shard_rows=4096):
    with open(path, "rb") as file:
        head = file.read(HEADER.size)
        if len(head) != HEADER.size:
            raise ValueError("invalid header")
        magic, count, reserved = HEADER.unpack(head)
        data = file.read()
    if magic != MAGIC or reserved or len(data) != 16 * count:
        raise ValueError("invalid file layout")
    flat = array("d")
    flat.frombytes(data)
    del data  # drop the raw byte copy before the audit allocates scratch
    if sys.byteorder != "little":
        flat.byteswap()
    return audit(flat, huber_k=huber_k, shard_rows=shard_rows)


def generate(path, n, seed):
    rng = random.Random(seed)
    with open(path, "wb") as file:
        file.write(HEADER.pack(MAGIC, n, 0))
        for i in range(n):
            x = (rng.randrange(-4096, 4097) + rng.randrange(-4096, 4097)) / 128
            if i % 127 == 0:
                x += 800 if i % 2 else -800
            w = 0 if i % 101 == 0 and i > 0 else 1 + rng.randrange(13) / 4
            file.write(struct.pack("<dd", x, w))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("audit", "gen", "bench"))
    parser.add_argument("path", nargs="?")
    parser.add_argument("--rows", type=int, default=500000)
    parser.add_argument("--seed", type=int, default=120)
    parser.add_argument("--huber-k", type=float, default=1.345)
    parser.add_argument("--shard-rows", type=int, default=4096)
    args = parser.parse_args()
    try:
        if args.command == "gen":
            generate(args.path, args.rows, args.seed)
            result = dict(ok=True, n=args.rows)
        else:
            if args.command == "bench" and args.path is None:
                with tempfile.TemporaryDirectory() as temp:
                    path = Path(temp) / "bench.bin"
                    generate(path, args.rows, args.seed)
                    start = time.perf_counter()
                    result = audit_file(path, huber_k=args.huber_k,
                                        shard_rows=args.shard_rows)
                    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    result.update(seconds=time.perf_counter() - start,
                                  rss_bytes=peak * (1 if sys.platform == "darwin" else 1024))
            else:
                start = time.perf_counter()
                result = audit_file(args.path, huber_k=args.huber_k,
                                    shard_rows=args.shard_rows)
                if args.command == "bench":
                    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    result.update(seconds=time.perf_counter() - start,
                                  rss_bytes=peak * (1 if sys.platform == "darwin" else 1024))
        print(json.dumps(result))
        return 0
    except (ValueError, OSError) as error:
        print(json.dumps(dict(ok=False, error=str(error))))
        return 1


if __name__ == "__main__":
    sys.exit(main())
