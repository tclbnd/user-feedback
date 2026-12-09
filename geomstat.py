"""Audit the weighted means and log dispersion of positive readings."""

from array import array
import ctypes
import os
import struct
import sys

HEADER = struct.Struct("<8sQQ")
FLOAT_ROW = struct.Struct("<dd")
COUNT_ROW = struct.Struct("<dQ")
MAGIC = b"GEOM01\0\0"


class _Report(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_uint64),
        ("positive", ctypes.c_uint64),
        ("arith_mean", ctypes.c_double),
        ("geom_mean", ctypes.c_double),
        ("harm_mean", ctypes.c_double),
        ("log_sd", ctypes.c_double),
        ("gcv", ctypes.c_double),
    ]


_NATIVE = None


def _native():
    global _NATIVE
    if _NATIVE is None:
        name = "libgeom.dylib" if sys.platform == "darwin" else "libgeom.so"
        library = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
        lib = ctypes.CDLL(library)
        lib.acc_flat.argtypes = [
            ctypes.POINTER(ctypes.c_double), ctypes.c_size_t, ctypes.c_size_t,
            ctypes.POINTER(_Report),
        ]
        lib.acc_file.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(_Report)]
        lib.acc_flat.restype = lib.acc_file.restype = ctypes.c_int
        _NATIVE = lib
    return _NATIVE


def _positive_int(value, name):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a positive integer")
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _double_buffer(flat_rows):
    if isinstance(flat_rows, array) and flat_rows.typecode == "d":
        return flat_rows
    if isinstance(flat_rows, (str, bytes, bytearray)):
        raise ValueError("flat rows must be a sequence of numeric pairs")

    buffer = array("d")
    try:
        iterator = iter(flat_rows)
    except TypeError as exc:
        raise ValueError("expected flat pairs of real numbers") from exc

    for value in iterator:
        if isinstance(value, bool) or isinstance(value, (str, bytes, bytearray)):
            raise ValueError("flat rows must contain real numeric values")
        try:
            buffer.append(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("expected flat pairs of real numbers") from exc
    return buffer


def _result(status, report):
    if status == 2:
        raise OSError("unable to read observations")
    if status == 3:
        raise ValueError("ACC_RANGE: statistic exceeds supported range")
    if status:
        raise ValueError("invalid readings, weights, or file format")
    return {"ok": True, **{name: getattr(report, name) for name, _ in report._fields_}}


def audit(flat_rows, *, shard_rows=4096):
    """Accept a flat sequence or iterator of alternating readings and weights."""
    batch = _positive_int(shard_rows, "shard_rows")
    buf = _double_buffer(flat_rows)
    if not buf or len(buf) % 2:
        raise ValueError("expected non-empty sequence of (x, weight) pairs")
    report = _Report()
    view = (ctypes.c_double * len(buf)).from_buffer(buf)
    status = _native().acc_flat(view, len(buf) // 2, batch, ctypes.byref(report))
    return _result(status, report)


def audit_file(path, *, shard_rows=4096):
    """Audit a binary file. Its contents must stay fixed until this call returns."""
    batch = _positive_int(shard_rows, "shard_rows")
    encoded = os.fsencode(path)
    if b"\0" in encoded:
        raise ValueError("invalid path")
    report = _Report()
    status = _native().acc_file(encoded, batch, ctypes.byref(report))
    return _result(status, report)


def generate(path, count, layout=0):
    """Generate deterministic positive readings for examples and benchmarks."""
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count < 2**64:
        raise ValueError("count must be an integer in [1, 2**64)")
    if isinstance(layout, bool) or not isinstance(layout, int) or layout not in (0, 1):
        raise ValueError("layout must be 0 or 1")
    rec = COUNT_ROW if layout else FLOAT_ROW
    period = []
    for i in range(257):
        x = 0.5 + (i * 61 % 257) / 16
        weight = 1 + i * 17 % 19
        period.append(rec.pack(x, weight if layout else weight / 8))
    data = b"".join(period)
    repeats, remainder = divmod(count, len(period))
    with open(path, "wb") as output:
        output.write(HEADER.pack(MAGIC, count, layout))
        for _ in range(repeats):
            output.write(data)
        output.write(data[:remainder * rec.size])


def _json_string(value):
    pieces = ['"']
    for char in value:
        if char == '"':
            pieces.append('\\"')
        elif char == "\\":
            pieces.append("\\\\")
        elif char == "\b":
            pieces.append("\\b")
        elif char == "\f":
            pieces.append("\\f")
        elif char == "\n":
            pieces.append("\\n")
        elif char == "\r":
            pieces.append("\\r")
        elif char == "\t":
            pieces.append("\\t")
        elif ord(char) < 0x20:
            pieces.append(f"\\u{ord(char):04x}")
        elif ord(char) > 0x7e:
            code = ord(char)
            if code > 0xFFFF:
                code -= 0x10000
                high = 0xD800 + (code >> 10)
                low = 0xDC00 + (code & 0x3FF)
                pieces.append(f"\\u{high:04x}\\u{low:04x}")
            else:
                pieces.append(f"\\u{code:04x}")
        else:
            pieces.append(char)
    pieces.append('"')
    return "".join(pieces)


def _json_dumps(value):
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return _json_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, dict):
        return "{" + ",".join(
            _json_string(str(key)) + ":" + _json_dumps(item)
            for key, item in value.items()
        ) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_json_dumps(item) for item in value) + "]"
    raise TypeError("value is not JSON serializable")


def _parse_cli(argv):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise ValueError("missing command: expected gen, audit, or bench")
    if args[0] in ("-h", "--help", "help"):
        print(
            "usage: geomstat.py {gen,audit,bench} path "
            "[--rows N] [--layout 0|1] [--shard-rows N]\n"
            "\n"
            "  gen PATH [--rows N] [--layout 0|1]\n"
            "  audit PATH [--shard-rows N]\n"
            "  bench PATH [--shard-rows N]"
        )
        return None

    command = args.pop(0)
    if command not in ("gen", "audit", "bench"):
        raise ValueError(f"unknown command: {command}")

    positional = []
    options = {}
    index = 0
    while index < len(args):
        token = args[index]
        if token.startswith("--") and "=" in token:
            key, raw_value = token[2:].split("=", 1)
            options[key.replace("-", "_")] = raw_value
            index += 1
        elif token.startswith("--"):
            key = token[2:].replace("-", "_")
            if index + 1 >= len(args):
                raise ValueError(f"option --{key} requires a value")
            options[key] = args[index + 1]
            index += 2
        elif token.startswith("-") and token != "-":
            raise ValueError(f"unknown option: {token}")
        else:
            positional.append(token)
            index += 1

    if len(positional) != 1:
        raise ValueError(f"{command} requires exactly one path")
    path = positional[0]

    if command == "gen":
        unknown = set(options) - {"rows", "layout"}
        if unknown:
            raise ValueError(f"unsupported option for gen: {next(iter(unknown))}")
        count = int(options.get("rows", 500_000))
        layout = int(options.get("layout", 0))
        return command, path, {"count": count, "layout": layout}

    shard_rows = int(options.get("shard_rows", 4096))
    unknown = set(options) - {"shard_rows"}
    if unknown:
        raise ValueError(f"unsupported option for {command}: {next(iter(unknown))}")
    return command, path, {"shard_rows": shard_rows}


def main(argv=None):
    try:
        parsed = _parse_cli(argv)
        if parsed is None:
            return 0
        command, path, options = parsed

        if command == "gen":
            generate(path, options["count"], options["layout"])
            result = {"ok": True, "n": options["count"]}
        else:
            import time

            started = time.perf_counter()
            result = audit_file(path, shard_rows=options["shard_rows"])
            if command == "bench":
                import resource

                elapsed = time.perf_counter() - started
                rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                result.update(
                    seconds=elapsed,
                    rss_bytes=rss if sys.platform == "darwin" else rss * 1024,
                )

        print(_json_dumps(result))
        return 0
    except (ValueError, OSError) as exc:
        print(_json_dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
