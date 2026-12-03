"""Basic fragment selection and case runner prototype."""
from .parser import CsvSpecError, export_csv, parse_csv


def parse_fragment(fragment):
    try:
        raw = fragment.lstrip("#").split(";", 1)[0]
        kind, spec = raw.split("=", 1)
        parts = spec.split("-")
        start = int(parts[0])
        end = int(parts[1]) if len(parts) > 1 else start
        return {"kind": kind, "header_mode": "absent", "ranges": [(start, end)]}
    except Exception:
        return None


def select_csv(data=None, chunks=None, fragment="", strict_columns=True, strip_bom=True):
    parsed = parse_csv(data=data, chunks=chunks, header=False, strict_columns=strict_columns, strip_bom=strip_bom)
    records = parsed["rows"]
    frag = parse_fragment(fragment)
    if frag is None or frag["kind"] not in ("row", "col"):
        return {"ok": False, "kind": None, "header_mode": None, "selected_header": None,
                "selected_rows": [], "selected_cols": [], "rows": [], "cells": None, "error_code": "INVALID_FRAGMENT"}
    s, e = frag["ranges"][0]
    if frag["kind"] == "row":
        idxs = list(range(s, min(e, len(records)) + 1))
        rows = [records[i - 1] for i in idxs]
        cols = list(range(1, parsed["column_count"] + 1))
        return {"ok": True, "kind": "row", "header_mode": "absent", "selected_header": None,
                "selected_rows": idxs, "selected_cols": cols, "rows": rows, "cells": None, "error_code": None}
    idxs = list(range(s, min(e, parsed["column_count"]) + 1))
    rows = [[r[c - 1] for c in idxs] for r in records]
    r_idxs = list(range(1, len(records) + 1)) if idxs else []
    return {"ok": True, "kind": "col", "header_mode": "absent", "selected_header": None,
            "selected_rows": r_idxs, "selected_cols": idxs, "rows": rows, "cells": None, "error_code": None}


def run_pipeline(data=None, chunks=None, fragment="", sanitize=True, allow_negative_numbers=False, strict_columns=True, strip_bom=True, crlf=True):
    sel = select_csv(data=data, chunks=chunks, fragment=fragment, strict_columns=strict_columns, strip_bom=strip_bom)
    if not sel["ok"]:
        return {"ok": False, "bom_stripped": False, "kind": None, "header_mode": None,
                "selected_rows": [], "selected_cols": [], "row_count": 0, "sanitized_count": 0,
                "csv": None, "error_code": sel["error_code"]}
    exp = export_csv(sel["rows"], header=sel["selected_header"], sanitize=sanitize, allow_negative_numbers=allow_negative_numbers, crlf=crlf)
    return {"ok": True, "bom_stripped": False, "kind": sel["kind"], "header_mode": sel["header_mode"],
            "selected_rows": sel["selected_rows"], "selected_cols": sel["selected_cols"],
            "row_count": exp["row_count"], "sanitized_count": exp["sanitized_count"], "csv": exp["csv"], "error_code": None}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CsvSpecError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse":
                out = parse_csv(data=op.get("data"), chunks=op.get("chunks"), header=op.get("header", False),
                                strict_columns=op.get("strict_columns", True), strip_bom=op.get("strip_bom", True))
            elif k == "select":
                out = select_csv(data=op.get("data"), chunks=op.get("chunks"), fragment=op.get("fragment", ""),
                                 strict_columns=op.get("strict_columns", True), strip_bom=op.get("strip_bom", True))
            elif k == "export":
                out = export_csv(op.get("rows", []), header=op.get("header"), sanitize=op.get("sanitize", True),
                                 allow_negative_numbers=op.get("allow_negative_numbers", False), crlf=op.get("crlf", True))
            elif k == "pipeline":
                out = run_pipeline(data=op.get("data"), chunks=op.get("chunks"), fragment=op.get("fragment", ""),
                                   sanitize=op.get("sanitize", True), allow_negative_numbers=op.get("allow_negative_numbers", False),
                                   strict_columns=op.get("strict_columns", True), strip_bom=op.get("strip_bom", True), crlf=op.get("crlf", True))
            else:
                raise CsvSpecError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except CsvSpecError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
