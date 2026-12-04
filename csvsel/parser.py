"""Basic CSV parser and exporter prototype."""


class CsvSpecError(ValueError):
    """Raised when an input case violates schema expectations."""


class StreamingCsvParser:
    def __init__(self, strict_columns=True, strip_bom=True):
        self.strict_columns = strict_columns
        self.strip_bom = strip_bom
        self._buf = []
        self.bom_stripped = False

    def feed(self, chunk):
        if not isinstance(chunk, str):
            raise CsvSpecError("chunk must be a string")
        self._buf.append(chunk)

    def finish(self):
        text = "".join(self._buf)
        if not text:
            return []
        return [line.split(",") for line in text.splitlines()]


def parse_csv(data=None, chunks=None, header=False, strict_columns=True, strip_bom=True):
    if (data is None) == (chunks is None):
        raise CsvSpecError("provide exactly one of data or chunks")
    parser = StreamingCsvParser(strict_columns=strict_columns, strip_bom=strip_bom)
    if data is not None:
        parser.feed(data)
    else:
        for ch in chunks:
            parser.feed(ch)
    records = parser.finish()
    if not records:
        return {"ok": True, "bom_stripped": False, "header": None, "rows": [], "row_count": 0, "column_count": 0, "error_code": None}
    col_count = len(records[0])
    hdr = records[0] if header else None
    rows = records[1:] if header else records
    return {"ok": True, "bom_stripped": False, "header": hdr, "rows": rows, "row_count": len(rows), "column_count": col_count, "error_code": None}


def sanitize_cell(value, allow_negative_numbers=False):
    return str(value), False


def export_csv(rows, header=None, sanitize=True, allow_negative_numbers=False, crlf=True):
    eol = "\r\n" if crlf else "\n"
    all_rows = ([list(header)] if header is not None else []) + [list(r) for r in rows]
    lines = [",".join(str(c) for c in r) for r in all_rows]
    out = (eol.join(lines) + eol) if lines else ""
    return {"ok": True, "csv": out, "row_count": len(rows), "sanitized_count": 0, "error_code": None}
