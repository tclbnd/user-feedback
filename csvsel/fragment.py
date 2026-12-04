"""RFC 7111 fragment coordinate selection and JSON case runner."""
import re

from .parser import CsvSpecError, export_csv, parse_csv


_CANONICAL_INT = re.compile(r"^[1-9][0-9]*$")


class _FragmentSyntaxError(Exception):
    """Internal signal for an invalid RFC 7111 fragment syntax."""


def _canonical_int(token):
    if not isinstance(token, str) or not _CANONICAL_INT.match(token):
        raise _FragmentSyntaxError
    return int(token)


def _parse_index_range(token):
    """Parse one row/col range token: ``N``, ``N-M`` or ``N-*``.

    Returns ``(lo, hi)`` where ``hi is None`` denotes an open ``N-*`` end.
    """
    if "-" in token:
        left, right = token.split("-", 1)
        lo = _canonical_int(left)
        if right == "*":
            return lo, None
        hi = _canonical_int(right)
        if lo > hi:
            raise _FragmentSyntaxError
        return lo, hi
    value = _canonical_int(token)
    return value, value


def _parse_cell_bound(token, allow_star):
    if token == "*":
        if allow_star:
            return None
        raise _FragmentSyntaxError
    return _canonical_int(token)


def _parse_cell_ranges(spec):
    """Parse the ``cell=`` value into rectangle descriptors.

    Each descriptor is ``(r1, c1, r2, c2)`` with numeric coordinates and
    ``None`` for a ``*`` open end.  A point cell is represented as a
    rectangle with equal start/end coordinates.
    """
    ranges = []
    n = len(spec)
    pos = 0

    def read_token(p):
        start = p
        while p < n and spec[p] not in ",-":
            p += 1
        return spec[start:p], p

    def read_coord(p):
        row_token, p = read_token(p)
        if p >= n or spec[p] != ",":
            raise _FragmentSyntaxError
        p += 1  # consume the comma separating row and column
        col_token, p = read_token(p)
        return row_token, col_token, p

    while pos < n:
        r1_token, c1_token, pos = read_coord(pos)
        r1 = _parse_cell_bound(r1_token, allow_star=False)
        c1 = _parse_cell_bound(c1_token, allow_star=False)
        r2 = c2 = r1
        if pos < n and spec[pos] == "-":
            pos += 1  # consume the rectangle range separator
            r2_token, c2_token, pos = read_coord(pos)
            r2 = _parse_cell_bound(r2_token, allow_star=True)
            c2 = _parse_cell_bound(c2_token, allow_star=True)
            if r2 is not None and r1 > r2:
                raise _FragmentSyntaxError
            if c2 is not None and c1 > c2:
                raise _FragmentSyntaxError
        ranges.append((r1, c1, r2, c2))
        if pos < n:
            if spec[pos] != ",":
                raise _FragmentSyntaxError
            pos += 1  # consume the range-list separator
            if pos >= n:
                raise _FragmentSyntaxError  # trailing comma
    if not ranges:
        raise _FragmentSyntaxError
    return ranges


def parse_fragment(fragment):
    """Parse an RFC 7111 fragment selector.

    Returns a descriptor dict, or ``None`` when the syntax is invalid
    (callers map that to ``error_code="INVALID_FRAGMENT"``).
    """
    if not isinstance(fragment, str):
        return None
    try:
        text = fragment
        if text.startswith("#"):
            text = text[1:]  # at most one optional leading '#'
        if text == "":
            raise _FragmentSyntaxError

        parts = text.split(";")
        if len(parts) > 2:  # duplicate / unknown parameters
            raise _FragmentSyntaxError

        header_mode = "absent"  # RFC 7111 default baseline
        if len(parts) == 2:
            parameter = parts[1].lower()
            if not parameter.startswith("header="):
                raise _FragmentSyntaxError
            mode = parameter[len("header="):]
            if mode not in ("present", "absent"):
                raise _FragmentSyntaxError
            header_mode = mode

        selection = parts[0]
        if "=" not in selection:
            raise _FragmentSyntaxError
        kind_token, spec = selection.split("=", 1)
        kind = kind_token.lower()
        if kind not in ("row", "col", "cell"):
            raise _FragmentSyntaxError

        if kind in ("row", "col"):
            tokens = spec.split(",")
            if not tokens or any(token == "" for token in tokens):
                raise _FragmentSyntaxError
            ranges = [_parse_index_range(token) for token in tokens]
            return {"kind": kind, "header_mode": header_mode, "ranges": ranges}

        return {
            "kind": "cell",
            "header_mode": header_mode,
            "cell_ranges": _parse_cell_ranges(spec),
        }
    except _FragmentSyntaxError:
        return None


def _resolve_indices(ranges, total):
    """Clamp and merge ranges into sorted unique 1-based indices."""
    chosen = set()
    for lo, hi in ranges:
        if lo > total:
            continue  # completely out of bounds -> drop
        upper = total if hi is None else min(hi, total)
        if upper < lo:
            continue
        chosen.update(range(lo, upper + 1))
    return sorted(chosen)


def _field_at(record, column):
    """Return the 1-based column of a record, padding ragged rows with ''."""
    if column - 1 < len(record):
        return record[column - 1]
    return ""


def _select_failure(error_code):
    return {
        "ok": False,
        "kind": None,
        "header_mode": None,
        "selected_header": None,
        "selected_rows": [],
        "selected_cols": [],
        "rows": [],
        "cells": None,
        "error_code": error_code,
    }


def _select_from_parsed(parsed, frag):
    """Evaluate a parsed fragment descriptor against a ``parse_csv`` result.

    The CSV is parsed with ``header=False``; the fragment's own
    ``header=present|absent`` baseline decides which physical record is the
    header and where 1-based data-row numbering starts.
    """
    if not parsed.get("ok"):
        return _select_failure(parsed.get("error_code") or "INVALID_FRAGMENT")

    kind = frag["kind"]
    header_mode = frag["header_mode"]
    records = parsed["rows"]  # every physical record (parse used header=False)
    width = parsed["column_count"]

    if header_mode == "present":
        header_record = records[0] if records else None
        data_records = records[1:]
    else:
        header_record = None
        data_records = records
    data_total = len(data_records)

    if kind == "row":
        selected_rows = _resolve_indices(frag["ranges"], data_total)
        selected_cols = list(range(1, width + 1))
        rows = [list(data_records[row - 1]) for row in selected_rows]
        selected_header = (
            list(header_record)
            if header_mode == "present" and header_record is not None
            else None
        )
        return {
            "ok": True,
            "kind": "row",
            "header_mode": header_mode,
            "selected_header": selected_header,
            "selected_rows": selected_rows,
            "selected_cols": selected_cols,
            "rows": rows,
            "cells": None,
            "error_code": None,
        }

    if kind == "col":
        selected_cols = _resolve_indices(frag["ranges"], width)
        if not selected_cols:
            return {
                "ok": True,
                "kind": "col",
                "header_mode": header_mode,
                "selected_header": [] if header_mode == "present" else None,
                "selected_rows": [],
                "selected_cols": [],
                "rows": [],
                "cells": None,
                "error_code": None,
            }
        selected_rows = list(range(1, data_total + 1))
        rows = [
            [_field_at(data_records[row - 1], col) for col in selected_cols]
            for row in selected_rows
        ]
        if header_mode == "present":
            selected_header = (
                [_field_at(header_record, col) for col in selected_cols]
                if header_record is not None
                else []
            )
        else:
            selected_header = None
        return {
            "ok": True,
            "kind": "col",
            "header_mode": header_mode,
            "selected_header": selected_header,
            "selected_rows": selected_rows,
            "selected_cols": selected_cols,
            "rows": rows,
            "cells": None,
            "error_code": None,
        }

    # kind == "cell": union of clamped points / rectangles.
    cell_set = set()
    for r1, c1, r2, c2 in frag["cell_ranges"]:
        r_lo, c_lo = r1, c1
        r_hi = data_total if r2 is None else min(r2, data_total)
        c_hi = width if c2 is None else min(c2, width)
        if r_lo > data_total or c_lo > width or r_hi < r_lo or c_hi < c_lo:
            continue
        for row in range(r_lo, r_hi + 1):
            for col in range(c_lo, c_hi + 1):
                cell_set.add((row, col))

    cells = sorted(cell_set)
    selected_rows = sorted({row for row, _col in cells})
    selected_cols = sorted({col for _row, col in cells})
    # The output matrix is the Cartesian product of selected rows/cols;
    # coordinates outside the actual cell union are gaps filled with "".
    cell_values = {
        (row, col): _field_at(data_records[row - 1], col)
        for row, col in cell_set
    }
    rows = [
        [cell_values.get((row, col), "") for col in selected_cols]
        for row in selected_rows
    ]
    if header_mode == "present":
        selected_header = (
            [_field_at(header_record, col) for col in selected_cols]
            if header_record is not None
            else []
        )
    else:
        selected_header = None
    return {
        "ok": True,
        "kind": "cell",
        "header_mode": header_mode,
        "selected_header": selected_header,
        "selected_rows": selected_rows,
        "selected_cols": selected_cols,
        "rows": rows,
        "cells": [[row, col] for row, col in cells],
        "error_code": None,
    }


def select_csv(data=None, chunks=None, fragment="", strict_columns=True, strip_bom=True):
    """Parse CSV and evaluate an RFC 7111 ``fragment`` selector."""
    parsed = parse_csv(
        data=data, chunks=chunks, header=False,
        strict_columns=strict_columns, strip_bom=strip_bom,
    )
    if not parsed["ok"]:
        return _select_failure(parsed["error_code"])
    frag = parse_fragment(fragment)
    if frag is None:
        return _select_failure("INVALID_FRAGMENT")
    return _select_from_parsed(parsed, frag)


def _pipeline_failure(bom_stripped, error_code):
    return {
        "ok": False,
        "bom_stripped": bom_stripped,
        "kind": None,
        "header_mode": None,
        "selected_rows": [],
        "selected_cols": [],
        "row_count": 0,
        "sanitized_count": 0,
        "csv": None,
        "error_code": error_code,
    }


def run_pipeline(data=None, chunks=None, fragment="", sanitize=True,
                 allow_negative_numbers=False, strict_columns=True,
                 strip_bom=True, crlf=True):
    """Streaming parse -> fragment selection -> sanitized RFC 4180 export."""
    parsed = parse_csv(
        data=data, chunks=chunks, header=False,
        strict_columns=strict_columns, strip_bom=strip_bom,
    )
    bom_stripped = bool(parsed.get("bom_stripped"))
    if not parsed["ok"]:
        return _pipeline_failure(bom_stripped, parsed["error_code"])

    frag = parse_fragment(fragment)
    if frag is None:
        return _pipeline_failure(bom_stripped, "INVALID_FRAGMENT")

    selected = _select_from_parsed(parsed, frag)
    if not selected["ok"]:
        return _pipeline_failure(bom_stripped, selected["error_code"])

    exported = export_csv(
        selected["rows"],
        header=selected["selected_header"],
        sanitize=sanitize,
        allow_negative_numbers=allow_negative_numbers,
        crlf=crlf,
    )
    return {
        "ok": True,
        "bom_stripped": bom_stripped,
        "kind": selected["kind"],
        "header_mode": selected["header_mode"],
        "selected_rows": selected["selected_rows"],
        "selected_cols": selected["selected_cols"],
        "row_count": exported["row_count"],
        "sanitized_count": exported["sanitized_count"],
        "csv": exported["csv"],
        "error_code": None,
    }


_BOOL_FIELDS = (
    "strict_columns",
    "strip_bom",
    "sanitize",
    "allow_negative_numbers",
    "crlf",
)
_DATA_OPS = ("parse", "select", "pipeline")


def _validate_op(op):
    """Validate one case operation schema; return its normalized op name."""
    if not isinstance(op, dict):
        raise CsvSpecError("each operation must be a JSON object")
    kind = op.get("op")
    if not isinstance(kind, str) or kind == "":
        raise CsvSpecError("operation is missing a string 'op'")
    if kind not in ("parse", "select", "export", "pipeline"):
        raise CsvSpecError(f"unsupported op: {kind!r}")

    for flag in _BOOL_FIELDS:
        if flag in op and not isinstance(op[flag], bool):
            raise CsvSpecError(f"operation {kind!r}: field {flag!r} must be a boolean")

    # On parse, ``header`` is a boolean baseline switch; on export it is
    # the optional header row (list[str] | null) and is validated below.
    if kind == "parse" and "header" in op and not isinstance(op["header"], bool):
        raise CsvSpecError("operation 'parse': field 'header' must be a boolean")

    if "data" in op and op["data"] is not None and not isinstance(op["data"], str):
        raise CsvSpecError(f"operation {kind!r}: field 'data' must be a string")

    if "chunks" in op and op["chunks"] is not None:
        chunks = op["chunks"]
        if not isinstance(chunks, list):
            raise CsvSpecError(f"operation {kind!r}: field 'chunks' must be a list of strings")
        for chunk in chunks:
            if not isinstance(chunk, str):
                raise CsvSpecError(f"operation {kind!r}: 'chunks' elements must be strings")

    if "fragment" in op and not isinstance(op["fragment"], str):
        raise CsvSpecError(f"operation {kind!r}: field 'fragment' must be a string")

    if kind in _DATA_OPS:
        has_data = "data" in op and op["data"] is not None
        has_chunks = "chunks" in op and op["chunks"] is not None
        if has_data == has_chunks:
            raise CsvSpecError(f"operation {kind!r}: provide exactly one of data or chunks")

    if kind == "export":
        rows = op.get("rows", [])
        if not isinstance(rows, list):
            raise CsvSpecError("operation 'export': field 'rows' must be a list")
        header = op.get("header")
        if header is not None:
            if not isinstance(header, list):
                raise CsvSpecError("operation 'export': field 'header' must be a list or null")
            if len(header) == 0:
                raise CsvSpecError("operation 'export': empty 'header' list is not allowed")

    return kind


def evaluate_case(case, default_name="case"):
    name = default_name
    if isinstance(case, dict) and isinstance(case.get("name"), str):
        name = case["name"]
    try:
        if not isinstance(case, dict):
            raise CsvSpecError("case must be a JSON object")
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise CsvSpecError("case must contain an 'operations' list")
        results = []
        for op in operations:
            kind = _validate_op(op)
            if kind == "parse":
                out = parse_csv(
                    data=op.get("data"), chunks=op.get("chunks"),
                    header=op.get("header", False),
                    strict_columns=op.get("strict_columns", True),
                    strip_bom=op.get("strip_bom", True),
                )
            elif kind == "select":
                out = select_csv(
                    data=op.get("data"), chunks=op.get("chunks"),
                    fragment=op.get("fragment", ""),
                    strict_columns=op.get("strict_columns", True),
                    strip_bom=op.get("strip_bom", True),
                )
            elif kind == "export":
                out = export_csv(
                    op.get("rows", []), header=op.get("header"),
                    sanitize=op.get("sanitize", True),
                    allow_negative_numbers=op.get("allow_negative_numbers", False),
                    crlf=op.get("crlf", True),
                )
            else:  # pipeline
                out = run_pipeline(
                    data=op.get("data"), chunks=op.get("chunks"),
                    fragment=op.get("fragment", ""),
                    sanitize=op.get("sanitize", True),
                    allow_negative_numbers=op.get("allow_negative_numbers", False),
                    strict_columns=op.get("strict_columns", True),
                    strip_bom=op.get("strip_bom", True),
                    crlf=op.get("crlf", True),
                )
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except CsvSpecError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
