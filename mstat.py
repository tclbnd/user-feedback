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


def audit(flat_rows, *, huber_k=1.345, shard_rows=4096):
    data = array("d", flat_rows)
    if not data or len(data) % 2 or shard_rows < 1 or huber_k <= 0:
        raise ValueError("invalid sample")
    library = c.CDLL(str(LIB.resolve()))
    library.summary.argtypes = [c.POINTER(c.c_double), c.c_size_t, c.c_double, c.POINTER(c.c_double)]
    result = (c.c_double * len(FIELDS))()
    status = library.summary((c.c_double * len(data)).from_buffer(data), len(data) // 2, huber_k, result)
    if status < 1:
        raise ValueError("invalid sample")
    stats = {name: value if math.isfinite(value) else None for name, value in zip(FIELDS, result)}
    return dict(ok=True, n=len(data) // 2, positive=status, **stats)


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
            with tempfile.TemporaryDirectory() as temp:
                path = args.path
                if path is None and args.command == "bench":
                    path = Path(temp) / "bench.bin"
                    generate(path, args.rows, args.seed)
                start = time.perf_counter()
                result = audit_file(path, huber_k=args.huber_k, shard_rows=args.shard_rows)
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
