"""Streaming RFC 4180 CSV parser and RFC 4180 safe exporter.

Character-at-a-time state machine; all parser state survives arbitrary
chunk splits (CR/LF pairs, doubled quotes, multiline quoted fields).
"""
import re


class CsvSpecError(ValueError):
    """Raised when an input case violates schema expectations."""


# Deterministic parse error codes (surfaced as ``error_code`` in results).
UNTERMINATED_QUOTE = "UNTERMINATED_QUOTE"
CHAR_AFTER_QUOTE = "CHAR_AFTER_QUOTE"
UNEXPECTED_QUOTE = "UNEXPECTED_QUOTE"
BARE_CR = "BARE_CR"
COLUMN_MISMATCH = "COLUMN_MISMATCH"

_BOM = "﻿"

# Spreadsheet formula-injection trigger characters.
_PREFIX_CHARS = frozenset({"=", "+", "-", "@", "\t", "\r"})

# Strict "pure negative number" exemption for sanitization.
_NEGATIVE_NUMBER_RE = re.compile(r"^-[0-9]+(?:\.[0-9]+)?$")

# Parser field modes.
_MODE_START = "start"              # first character of a field (after record start / comma)
_MODE_UNQUOTED = "unquoted"        # inside an unquoted field
_MODE_QUOTED = "quoted"            # inside a double-quoted field
_MODE_AFTER_QUOTE = "after_quote"  # closing quote seen, awaiting comma / line ending / EOF


class StreamingCsvParser:
    """Incremental RFC 4180 CSV parser.

    Feed raw text chunks with :meth:`feed`, then call :meth:`finish` to
    retrieve the completed records (each a list of ``str`` fields).  When
    a strict-RFC violation is encountered ``error_code`` is set to one of
    the module-level codes.
    """

    def __init__(self, strict_columns=True, strip_bom=True):
        self.strict_columns = strict_columns
        self.strip_bom = strip_bom
        self.records = []
        self.error_code = None
        self.bom_stripped = False
        #: Width of the first completed record (0 for an empty stream).
        self.column_count = 0

        self._at_stream_start = True
        self._mode = _MODE_START
        self._field = []
        self._record = []
        # A CR outside quotes was the last character of the previous chunk
        # and its successor (LF or otherwise) has not been observed yet.
        self._cr_pending = False
        # A quote inside a quoted field was the last character of the
        # previous chunk; it may be the first half of a doubled quote pair.
        self._quote_pending = False

    # -- feeding -----------------------------------------------------------

    def feed(self, chunk):
        if not isinstance(chunk, str):
            raise CsvSpecError("chunk must be a string")
        if self.error_code is not None:
            return self

        n = len(chunk)
        i = 0

        # Resolve a CR that was deferred at the end of the previous chunk.
        if self._cr_pending:
            self._cr_pending = False
            if n == 0:
                # Still no successor information; keep waiting.
                self._cr_pending = True
                return self
            if chunk[0] == "\n":
                # CRLF record delimiter split across chunks.
                self._emit_record()
                i = 1
            else:
                self._fail(BARE_CR)
                return self

        # Resolve a quote that was deferred at the end of the previous chunk.
        if self._quote_pending:
            self._quote_pending = False
            if n == 0:
                self._quote_pending = True
                return self
            if chunk[0] == '"':
                # Doubled quote across the chunk boundary -> literal quote.
                self._field.append('"')
                self._mode = _MODE_QUOTED
                i = 1
            else:
                # The deferred quote was the closing quote; reprocess the
                # current character in "after closing quote" mode.
                self._mode = _MODE_AFTER_QUOTE

        while i < n:
            ch = chunk[i]
            i += 1

            # At most one leading UTF-8 BOM, only at the very start of the
            # stream (empty preceding chunks carry no characters).
            if self._at_stream_start:
                self._at_stream_start = False
                if self.strip_bom and ch == _BOM:
                    self.bom_stripped = True
                    continue

            if self.error_code is not None:
                return self

            if self._mode == _MODE_QUOTED:
                i += self._feed_quoted(ch, chunk, i)
            else:
                i += self._feed_outside(ch, chunk, i)

            if self.error_code is not None:
                return self

        return self

    def _feed_quoted(self, ch, chunk, next_index):
        """Process one char inside a quoted field.

        Returns the number of additional lookahead characters consumed
        (the partner quote of a doubled quote pair).
        """
        if ch != '"':
            # Commas, CR, LF and CRLF are preserved verbatim inside quoted
            # fields (including multi-line values).
            self._field.append(ch)
            return 0
        if next_index < len(chunk) and chunk[next_index] == '"':
            # Escaped double quote -> one literal double quote.
            self._field.append('"')
            return 1
        if next_index < len(chunk):
            # Closing quote with a following character already available.
            self._mode = _MODE_AFTER_QUOTE
            return 0
        # The quote is the final character of this chunk; defer the
        # decision until the next chunk or finish().
        self._quote_pending = True
        return 0

    def _feed_outside(self, ch, chunk, next_index):
        """Process one character outside quoted mode.

        Returns the number of additional lookahead characters consumed
        (the LF of a CRLF delimiter).
        """
        if ch == ",":
            self._finish_field()
            self._mode = _MODE_START
            return 0

        if ch == "\n":
            self._emit_record()
            return 0

        if ch == "\r":
            if next_index < len(chunk) and chunk[next_index] == "\n":
                # CRLF delimiter; consume the paired LF as well.
                self._emit_record()
                return 1
            if next_index < len(chunk):
                # CR followed by something other than LF -> bare CR.
                self._fail(BARE_CR)
                return 0
            # CR is the final character of this chunk; defer resolution.
            self._cr_pending = True
            return 0

        if self._mode == _MODE_AFTER_QUOTE:
            # Only comma, CRLF/LF or EOF may follow a closing quote.
            self._fail(CHAR_AFTER_QUOTE)
            return 0

        if ch == '"':
            if self._mode == _MODE_START:
                # A quote is special only when it is the very first char of
                # a field (no leading whitespace).
                self._mode = _MODE_QUOTED
            else:
                # A quote inside an unquoted field (e.g. a "x" fragment).
                self._fail(UNEXPECTED_QUOTE)
            return 0

        if self._mode == _MODE_START:
            self._mode = _MODE_UNQUOTED
        self._field.append(ch)
        return 0

    # -- finalisation ------------------------------------------------------

    def finish(self):
        """Flush the parser and return the list of completed records."""
        if self.error_code is not None:
            return self.records

        if self._cr_pending:
            # A trailing CR with no LF successor is a bare CR.
            self._fail(BARE_CR)
            return self.records

        if self._quote_pending:
            # The stream ends right after a quote; treat it as the closing
            # quote at EOF, which is explicitly allowed.
            self._quote_pending = False
            self._emit_record()
            return self.records

        if self._mode == _MODE_QUOTED:
            # EOF reached while still inside an open quoted field.
            self._fail(UNTERMINATED_QUOTE)
            return self.records

        # A final record without a trailing line ending.  When the stream
        # ended with a delimiter the state was already reset and nothing is
        # pending, so no phantom empty record is produced.
        if self._record or self._field:
            self._emit_record()
        return self.records

    # -- helpers -----------------------------------------------------------

    def _finish_field(self):
        self._record.append("".join(self._field))
        self._field = []

    def _emit_record(self):
        self._finish_field()
        record = self._record
        self.records.append(record)
        self._record = []
        self._field = []
        self._mode = _MODE_START
        width = len(record)
        if self.column_count == 0:
            self.column_count = width
        elif self.strict_columns and width != self.column_count:
            self._fail(COLUMN_MISMATCH)

    def _fail(self, code):
        if self.error_code is None:
            self.error_code = code


def parse_csv(data=None, chunks=None, header=False, strict_columns=True, strip_bom=True):
    """Parse a CSV document from ``data`` (str) or ``chunks`` (list[str]).

    Returns a result dict with ``ok`` and either the parsed payload or a
    deterministic ``error_code``.  When ``header`` is true the first
    physical record is returned as ``header`` and excluded from ``rows``.
    """
    if (data is None) == (chunks is None):
        raise CsvSpecError("provide exactly one of data or chunks")
    if data is not None and not isinstance(data, str):
        raise CsvSpecError("data must be a string")
    if chunks is not None:
        if not isinstance(chunks, (list, tuple)):
            raise CsvSpecError("chunks must be a list of strings")
        for chunk in chunks:
            if not isinstance(chunk, str):
                raise CsvSpecError("chunks must contain only strings")

    parser = StreamingCsvParser(strict_columns=strict_columns, strip_bom=strip_bom)
    if data is not None:
        parser.feed(data)
    else:
        for chunk in chunks:
            parser.feed(chunk)
    records = parser.finish()

    if parser.error_code is not None:
        return {
            "ok": False,
            "bom_stripped": parser.bom_stripped,
            "header": None,
            "rows": [],
            "row_count": 0,
            "column_count": 0,
            "error_code": parser.error_code,
        }

    if not records:
        return {
            "ok": True,
            "bom_stripped": parser.bom_stripped,
            "header": None,
            "rows": [],
            "row_count": 0,
            "column_count": 0,
            "error_code": None,
        }

    column_count = parser.column_count or len(records[0])
    if header:
        parsed_header = list(records[0])
        rows = [list(record) for record in records[1:]]
    else:
        parsed_header = None
        rows = [list(record) for record in records]

    return {
        "ok": True,
        "bom_stripped": parser.bom_stripped,
        "header": parsed_header,
        "rows": rows,
        "row_count": len(rows),
        "column_count": column_count,
        "error_code": None,
    }


def sanitize_cell(value, allow_negative_numbers=False):
    """Sanitize one exported cell against spreadsheet formula injection.

    Returns ``(sanitized_value, changed)``.  A leading trigger character
    gets one ASCII apostrophe prepended, except that a cell strictly
    matching the pure-negative-number pattern is left untouched when
    ``allow_negative_numbers`` is true.
    """
    text = value if isinstance(value, str) else str(value)
    if text and text[0] in _PREFIX_CHARS:
        if allow_negative_numbers and _NEGATIVE_NUMBER_RE.fullmatch(text):
            return text, False
        return "'" + text, True
    return text, False


def serialize_field(value):
    """Serialize a single field according to RFC 4180 quoting rules."""
    text = value if isinstance(value, str) else str(value)
    if any(ch in text for ch in (",", '"', "\r", "\n")):
        return '"' + text.replace('"', '""') + '"'
    return text


def export_csv(rows, header=None, sanitize=True, allow_negative_numbers=False, crlf=True):
    """Serialize rectangular ``rows`` to an RFC 4180 CSV document.

    ``header`` is an optional header row (``list[str]``); a non-null empty
    header list is a schema error.  Every output row is terminated with the
    selected line ending; an empty document (no header and no rows)
    serializes to ``""``.
    """
    if not isinstance(rows, list):
        raise CsvSpecError("export rows must be a list")
    if header is not None:
        if not isinstance(header, list):
            raise CsvSpecError("export header must be a list or null")
        if len(header) == 0:
            raise CsvSpecError("export header must not be an empty list")

    width = len(header) if header is not None else (len(rows[0]) if rows else 0)
    for index, row in enumerate(rows):
        if not isinstance(row, (list, tuple)):
            raise CsvSpecError(f"export row {index} must be a list")
        if len(row) != width:
            raise CsvSpecError("export rows must be rectangular and match header width")

    eol = "\r\n" if crlf else "\n"
    sanitized_count = 0
    lines = []

    def render(cells):
        nonlocal sanitized_count
        rendered = []
        for cell in cells:
            if sanitize:
                text, changed = sanitize_cell(cell, allow_negative_numbers)
                if changed:
                    sanitized_count += 1
            else:
                text = cell if isinstance(cell, str) else str(cell)
            rendered.append(serialize_field(text))
        return ",".join(rendered)

    if header is not None:
        lines.append(render(header))
    for row in rows:
        lines.append(render(row))

    csv_text = (eol.join(lines) + eol) if lines else ""
    return {
        "ok": True,
        "csv": csv_text,
        "row_count": len(rows),
        "sanitized_count": sanitized_count,
        "error_code": None,
    }
