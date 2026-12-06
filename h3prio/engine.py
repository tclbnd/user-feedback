"""RFC 9218 extensible priority scheduler replay for HTTP/3 request streams.

Priority field values are Structured Fields (RFC 8941) dictionaries; the only
members defined by RFC 9218 are ``u`` (urgency, integer 0..7) and ``i``
(incremental, boolean).  Request streams on a client-initiated bidirectional
stream carry stream IDs that are 0 modulo 4 (RFC 9114).
"""
DEFAULT_URGENCY = 3
DEFAULT_INCREMENTAL = False
MIN_URGENCY = 0
MAX_URGENCY = 7
MAX_TICK = 10000

# RFC 8941 §3.3.1/§3.3.2 limits.
_SF_MAX_INTEGER = 999_999_999_999_999
_SF_MAX_DECIMAL_DIGITS = 3
_SF_INTEGER_DIGITS = 15
_SF_DECIMAL_DIGITS = 12

_SF_TCHAR = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_:-.%*!#$&'^~`|"
)
_SF_KEYCHAR = set("abcdefghijklmnopqrstuvwxyz0123456789_-.*")


class PriorityError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


# ---------------------------------------------------------------------------
# RFC 8941 Structured Fields dictionary parser (the subset needed by RFC 9218)
# ---------------------------------------------------------------------------
class _SFParseError(ValueError):
    """Raised while tokenizing a malformed Structured Field value."""


class _SFDictionaryParser:
    """Recursive-descent parser implementing RFC 8941 §4.2 dictionary."""

    def __init__(self, text):
        self.text = text
        self.pos = 0
        self.len = len(text)

    # -- shared helpers ----------------------------------------------------
    def _peek(self):
        return self.text[self.pos] if self.pos < self.len else ""

    def _skip_sp(self):
        # RFC 8941 §4.2: SP (0x20) only; OWS around the whole field is stripped
        # by the caller, and HTAB is never legal inside a field value.
        while self.pos < self.len and self.text[self.pos] == " ":
            self.pos += 1

    def _parse_key(self):
        start = self.pos
        c = self._peek()
        if not (("a" <= c <= "z") or c == "*"):
            raise _SFParseError("dictionary key must start with lcalpha or '*'")
        self.pos += 1
        while self.pos < self.len and self.text[self.pos] in _SF_KEYCHAR:
            self.pos += 1
        return self.text[start:self.pos]

    def _parse_parameters(self):
        params = {}
        while self._peek() == ";":
            self.pos += 1
            self._skip_sp()
            key = self._parse_key()
            if self._peek() == "=":
                self.pos += 1
                params[key] = self._parse_bare_item()
            else:
                params[key] = True
        return params

    # -- bare items (RFC 8941 §4.2.3.1) ------------------------------------
    def _parse_bare_item(self):
        c = self._peek()
        if c == "-" or ("0" <= c <= "9"):
            return self._parse_number()
        if c == '"':
            return self._parse_string()
        if c == "?":
            self.pos += 1
            if self._peek() not in ("0", "1"):
                raise _SFParseError("boolean must be '?0' or '?1'")
            value = self.text[self.pos] == "1"
            self.pos += 1
            return value
        if c == ":":
            return self._parse_byte_sequence()
        if ("a" <= c <= "z") or ("A" <= c <= "Z") or c == "*":
            return self._parse_token()
        raise _SFParseError("expected bare item")

    def _parse_number(self):
        start = self.pos
        if self._peek() == "-":
            self.pos += 1
        int_start = self.pos
        while "0" <= self._peek() <= "9":
            self.pos += 1
        if self.pos == int_start:
            raise _SFParseError("number needs at least one digit")
        if self._peek() != ".":
            digits = self.pos - int_start
            if digits > _SF_INTEGER_DIGITS:
                raise _SFParseError("integer exceeds 15 digits")
            value = int(self.text[start:self.pos])
            if not -_SF_MAX_INTEGER <= value <= _SF_MAX_INTEGER:
                raise _SFParseError("integer outside RFC 8941 range")
            return value
        # decimal
        dot = self.pos
        self.pos += 1
        frac_start = self.pos
        while "0" <= self._peek() <= "9":
            self.pos += 1
        if self.pos == frac_start:
            raise _SFParseError("decimal needs fractional digits")
        if self.pos - frac_start > _SF_DECIMAL_DIGITS:
            raise _SFParseError("decimal exceeds 12 fractional digits")
        if dot - int_start > _SF_INTEGER_DIGITS:
            raise _SFParseError("decimal integer component exceeds 15 digits")
        return float(self.text[start:self.pos])

    def _parse_string(self):
        self.pos += 1  # opening quote
        out = []
        while True:
            c = self._peek()
            if c == "":
                raise _SFParseError("unterminated string")
            if c == '"':
                self.pos += 1
                return "".join(out)
            if c == "\\":
                self.pos += 1
                nxt = self._peek()
                if nxt not in ('"', "\\"):
                    raise _SFParseError("invalid string escape")
                out.append(nxt)
                self.pos += 1
                continue
            if ord(c) < 0x20 or ord(c) > 0x7E:
                raise _SFParseError("string contains non-visible ASCII")
            out.append(c)
            self.pos += 1

    def _parse_byte_sequence(self):
        self.pos += 1  # opening colon
        start = self.pos
        while self.pos < self.len and self.text[self.pos] != ":":
            c = self.text[self.pos]
            if not (("a" <= c <= "z") or ("A" <= c <= "Z") or ("0" <= c <= "9") or c in "+/="):
                raise _SFParseError("invalid byte-sequence character")
            self.pos += 1
        if self._peek() != ":":
            raise _SFParseError("unterminated byte sequence")
        value = self.text[start:self.pos]
        self.pos += 1
        return ("bytes", value)

    def _parse_token(self):
        start = self.pos
        c = self._peek()
        if not (("a" <= c <= "z") or ("A" <= c <= "Z") or c == "*"):
            raise _SFParseError("token must start with ALPHA or '*'")
        self.pos += 1
        while self.pos < self.len and self.text[self.pos] in _SF_TCHAR:
            self.pos += 1
        return ("token", self.text[start:self.pos])

    # -- items, inner lists and dictionary members -------------------------
    def _parse_item(self):
        value = self._parse_bare_item()
        return value, self._parse_parameters()

    def _parse_inner_list(self):
        self.pos += 1  # opening '('
        members = []
        while True:
            self._skip_sp()
            if self._peek() == ")":
                self.pos += 1
                return ("innerlist", members), self._parse_parameters()
            if not members:
                if self._peek() == "":
                    raise _SFParseError("unterminated inner list")
            members.append(self._parse_item())
            if self._peek() not in (" ", ")"):
                raise _SFParseError("inner list members need SP or ')'")

    def parse_dictionary(self):
        result = {}
        self._skip_sp()
        if self._peek() == "":
            return result
        while True:
            key = self._parse_key()
            if self._peek() == "=":
                self.pos += 1
                if self._peek() == "(":
                    value = self._parse_inner_list()
                else:
                    value = self._parse_item()
            else:
                # RFC 8941 §3.2: bare member is a boolean true.
                value = (True, self._parse_parameters())
            result[key] = value
            self._skip_sp()
            if self._peek() == "":
                return result
            if self._peek() != ",":
                raise _SFParseError("dictionary members must be separated by ','")
            self.pos += 1
            self._skip_sp()
            if self._peek() == "":
                raise _SFParseError("trailing comma in dictionary")


def _parse_sf_dictionary(value):
    if not isinstance(value, str):
        raise _SFParseError("field value must be a string")
    parser = _SFDictionaryParser(value.strip(" "))
    result = parser.parse_dictionary()
    if parser.pos != parser.len:
        raise _SFParseError("trailing garbage after dictionary")
    return result


def priority_from_field(value, strict=False):
    """Parse a Priority field value (RFC 9218 §4, RFC 8941 §4.2 dictionary).

    Returns ``{"urgency": int, "incremental": bool}`` with defaults applied.

    ``strict=False`` follows RFC 9218 §5.4 for the request header field: a
    value that is not a valid Structured Field is ignored wholesale and the
    defaults are used.  ``strict=True`` follows §7.2 for the
    PRIORITY_UPDATE Priority Field Value: any parse failure raises
    H3_GENERAL_PROTOCOL_ERROR.

    Semantically inapplicable members (out-of-range ``u`` per §5.1, a
    non-boolean ``i`` per §5.4, or unknown members per §5.2) do not make the
    field malformed; the offending member is simply ignored.
    """
    parsed = None
    try:
        parsed = _parse_sf_dictionary(value)
    except (_SFParseError, IndexError):
        if strict:
            raise PriorityError(
                "H3_GENERAL_PROTOCOL_ERROR",
                "PRIORITY_UPDATE Priority Field Value is not a valid Structured Field",
            )
        return {"urgency": DEFAULT_URGENCY, "incremental": DEFAULT_INCREMENTAL}

    urgency, incremental = DEFAULT_URGENCY, DEFAULT_INCREMENTAL
    member = parsed.get("u")
    # bool is a subclass of int; an SF boolean is the wrong type for "u".
    if member is not None and isinstance(member[0], int) and not isinstance(member[0], bool):
        if MIN_URGENCY <= member[0] <= MAX_URGENCY:
            urgency = member[0]
        # §5.1: values outside 0..7 are ignored (recipient treats as malformed
        # parameter, not malformed field); the default urgency stands.
    member = parsed.get("i")
    if member is not None and isinstance(member[0], bool):
        incremental = member[0]
    return {"urgency": urgency, "incremental": incremental}


# ---------------------------------------------------------------------------
# Input validation (structural problems are always SCHEMA_ERROR)
# ---------------------------------------------------------------------------
def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _validate(payload):
    if not isinstance(payload, dict):
        raise PriorityError("SCHEMA_ERROR", "top level must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise PriorityError("SCHEMA_ERROR", "name must be a non-empty string")
    events = payload.get("events")
    if not isinstance(events, list) or not events:
        raise PriorityError("SCHEMA_ERROR", "events must be a non-empty array")

    last_tick = 0
    for pos, ev in enumerate(events):
        where = f"events[{pos}]"
        if not isinstance(ev, dict):
            raise PriorityError("SCHEMA_ERROR", f"{where} must be an object")
        op = ev.get("op")
        if op not in ("open", "update"):
            raise PriorityError("SCHEMA_ERROR", f"{where}.op must be 'open' or 'update'")
        tick = ev.get("at")
        if not _is_int(tick) or not 0 <= tick <= MAX_TICK:
            raise PriorityError("SCHEMA_ERROR", f"{where}.at must be an integer in 0..10000")
        if tick < last_tick:
            raise PriorityError("SCHEMA_ERROR", f"{where}.at must not decrease")
        last_tick = tick
        stream = ev.get("stream")
        if not _is_int(stream) or stream < 0:
            raise PriorityError("SCHEMA_ERROR", f"{where}.stream must be a non-negative integer")
        priority = ev.get("priority", None)
        if priority is not None and not isinstance(priority, str):
            raise PriorityError("SCHEMA_ERROR", f"{where}.priority must be a string")
        if op == "open":
            size = ev.get("size")
            if not _is_int(size) or not 1 <= size <= 1000:
                raise PriorityError("SCHEMA_ERROR", f"{where}.size must be an integer in 1..1000")
        elif priority is None:
            raise PriorityError("SCHEMA_ERROR", f"{where}.priority is required for update")
    return name, events


# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------
class Scheduler:
    def __init__(self):
        self.streams = {}
        self.updates = {"applied": 0, "buffered": 0, "ignored": 0}
        # Newest buffered PRIORITY_UPDATE per not-yet-opened stream (§7/§7.2):
        # stream id -> parsed {"urgency", "incremental"}.
        self._pending = {}
        # Per-urgency id of the last incremental stream served (§10 round-robin).
        self._rr_cursor = {}

    def open(self, ev, tick):
        sid = ev["stream"]
        if sid in self.streams:
            raise PriorityError(
                "H3_STREAM_CREATION_ERROR", f"stream {sid} is opened more than once"
            )
        # RFC 9218 §7.2 request-stream form targets a client-initiated
        # bidirectional request stream; such stream IDs are 0 modulo 4.
        if sid % 4 != 0:
            raise PriorityError(
                "H3_ID_ERROR", f"stream {sid} is not a client-initiated bidirectional request stream"
            )
        header = ev.get("priority")
        if header is None:
            params = {"urgency": DEFAULT_URGENCY, "incremental": DEFAULT_INCREMENTAL}
        else:
            # §5.4: a malformed request header field never fails the request.
            params = priority_from_field(header, strict=False)
        if sid in self._pending:
            # A buffered PRIORITY_UPDATE overrides the request header (§7).
            params = self._pending.pop(sid)
        self.streams[sid] = {
            "urgency": params["urgency"],
            "incremental": params["incremental"],
            "left": ev["size"],
            "opened_at": tick,
            "finished_at": None,
        }

    def update(self, ev):
        sid = ev["stream"]
        if sid % 4 != 0:
            raise PriorityError(
                "H3_ID_ERROR",
                f"PRIORITY_UPDATE on stream {sid} does not identify a request stream",
            )
        # §7.2: the Priority Field Value is parsed strictly; failure is fatal.
        params = priority_from_field(ev["priority"], strict=True)
        state = self.streams.get(sid)
        if state is None:
            # Reference to a stream that has not been opened yet: keep only the
            # newest update, to be applied when the stream opens.
            self._pending[sid] = params
            self.updates["buffered"] += 1
            return
        if state["left"] == 0:
            # Update for a stream that has already been fully sent: ignored.
            self.updates["ignored"] += 1
            return
        # §7: PRIORITY_UPDATE replaces the full prioritization, it does not
        # merge individual parameters with the previous value.
        state["urgency"] = params["urgency"]
        state["incremental"] = params["incremental"]
        self.updates["applied"] += 1

    def send(self, tick):
        live = [sid for sid, st in self.streams.items() if st["left"] > 0]
        if not live:
            return None
        target_urgency = min(self.streams[sid]["urgency"] for sid in live)
        peers = [sid for sid in live if self.streams[sid]["urgency"] == target_urgency]
        non_incremental = sorted(
            sid for sid in peers if not self.streams[sid]["incremental"]
        )
        if non_incremental:
            # Non-incremental responses go first within an urgency, in stream
            # id order; each is sent in full before peers are reconsidered.
            sid = non_incremental[0]
        else:
            incremental = sorted(peers)
            cursor = self._rr_cursor.get(target_urgency)
            nxt = [sid for sid in incremental if cursor is None or sid > cursor]
            sid = nxt[0] if nxt else incremental[0]
            self._rr_cursor[target_urgency] = sid
        st = self.streams[sid]
        st["left"] -= 1
        if st["left"] == 0:
            st["finished_at"] = tick
        return sid

    def busy(self):
        return any(st["left"] > 0 for st in self.streams.values())


def evaluate_case(payload):
    name, events = _validate(payload)
    sched = Scheduler()
    timeline = []
    idx, tick = 0, 0
    while idx < len(events) or sched.busy():
        while idx < len(events) and events[idx]["at"] <= tick:
            ev = events[idx]
            if ev["op"] == "open":
                sched.open(ev, tick)
            else:
                sched.update(ev)
            idx += 1
        timeline.append(sched.send(tick))
        tick += 1
    streams = [
        {
            "stream": sid,
            "urgency": st["urgency"],
            "incremental": st["incremental"],
            "opened_at": st["opened_at"],
            "finished_at": st["finished_at"],
        }
        for sid, st in sorted(sched.streams.items())
    ]
    return {
        "name": name,
        "valid": True,
        "error": None,
        "timeline": timeline,
        "streams": streams,
        "updates": dict(sched.updates),
    }

