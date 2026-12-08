"""Compute three weighted association scores from column buffers or binary shards."""
from array import array
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import argparse
import json
import struct
import sys
import time


_library = Path(__file__).resolve().with_name("libcorrcore.dylib")
_loader = ExtensionFileLoader("_corrcore", str(_library))
_spec = spec_from_file_location("_corrcore", _library, loader=_loader)
_core = module_from_spec(_spec)
_loader.exec_module(_core)
_HEADER = struct.Struct("<4sI")


def _column(values, code):
    try:
        view = memoryview(values)
    except TypeError:
        view = None
    if view is not None and view.ndim != 1:
        raise ValueError("expected a one-dimensional column")
    try:
        return array(code, values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid column") from exc


def merge(shards):
    """Compute one report over all shards, with common groups and rank populations."""
    try:
        source = iter(shards)
    except TypeError as exc:
        raise ValueError("expected an iterable of shards") from exc
    normalized = (tuple(_column(values, code) for values, code in zip(shard, "dddI"))
                  for shard in map(_four_columns, source))
    return _core.audit(tuple(normalized))


def _four_columns(shard):
    try:
        columns = tuple(shard)
    except TypeError as exc:
        raise ValueError("expected a shard of four columns") from exc
    if len(columns) != 4:
        raise ValueError("each shard needs four columns")
    return columns


def summarize(xs, ys, weights, groups):
    return merge(((xs, ys, weights, groups),))


def _shard(path):
    if sys.byteorder != "little":
        raise ValueError("binary shards require a little-endian host")
    data = Path(path).read_bytes()
    if len(data) < _HEADER.size:
        raise ValueError(f"{path}: incomplete header")
    magic, rows = _HEADER.unpack_from(data)
    if magic != b"CM01" or len(data) != _HEADER.size + 28 * rows:
        raise ValueError(f"{path}: invalid shard size or signature")
    view = memoryview(data)
    columns = []
    offset = _HEADER.size
    for code, width in (("d", 8), ("d", 8), ("d", 8), ("I", 4)):
        end = offset + rows * width
        columns.append(view[offset:end].cast(code))
        offset = end
    return tuple(columns)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("bench")
    audit = sub.add_parser("audit")
    audit.add_argument("shards", nargs="+")
    args = parser.parse_args()
    try:
        if args.command == "bench":
            columns = tuple(memoryview(data).cast(code)
                            for data, code in zip(_core.fixture(), "dddI"))
            start = time.perf_counter()
            result = summarize(*columns)
            result.update(n=len(columns[0]), seconds=round(time.perf_counter() - start, 7))
        else:
            result = merge(_shard(path) for path in args.shards)
        print(json.dumps(result, allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"corrmat: {exc}\n")


if __name__ == "__main__":
    main()
