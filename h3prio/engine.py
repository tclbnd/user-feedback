"""RFC 9218 extensible priority scheduler replay for HTTP/3 request streams.

References:
  RFC 9218 §4 (priority parameters), §5 (Priority header field),
  §7 / §7.2 (PRIORITY_UPDATE and stream ID type errors), §10 (scheduling).
  RFC 8941 §3.2 (item types), §4.2 (dictionary serialization/parsing).
"""
from collections import deque

# RFC 9218 §4.2: default urgency level; §4.3: responses are non-incremental
# unless "i" is set to true.
DEFAULT_URGENCY = 3
DEFAULT_INCREMENTAL = False
URGENCY_MIN = 0
URGENCY_MAX = 7
TICK_MIN = 0
TICK_MAX = 10000
SIZE_MIN = 1
SIZE_MAX = 1000

SCHEMA_ERROR = "SCHEMA_ERROR"
H3_ID_ERROR = "H3_ID_ERROR"
H3_STREAM_CREATION_ERROR = "H3_STREAM_CREATION_ERROR"
H3_GENERAL_PROTOCOL_ERROR = "H3_GENERAL_PROTOCOL_ERROR"


class PriorityError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


class _SFError(ValueError):
    """RFC 8941 structured-field syntax error (internal)."""


# ---------------------------------------------------------------------------
# RFC 8941 structured fields: the grammar needed for a Priority field value.
#
# A Priority field value is an sf-dictionary whose members are bare items
# (RFC 9218 §4.1).  The parser follows the RFC 8941 §4.2 parsing algorithms
# and supports the full item grammar, so unknown members carrying any valid
# item type are accepted and simply ignored.
# ---------------------------------------------------------------------------
_SF_OWS = (" ", "\t")
_SF_DIGITS = set("0123456789")
_SF_LCALPHA = set("abcdefghijklmnopqrstuvwxyz")
_SF_ALPHA = _SF_LCALPHA | set("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_SF_TCHAR = _SF_ALPHA | _SF_DIGITS | set("!#$%&'*+-.^_`|~")
_SF_B64ALPHA = _SF_ALPHA | _SF_DIGITS | set("+/=")
_SF_STRING_CHAR = {chr(c) for c in range(0x20, 0x7F)}  # SP / VCHAR


def _parse_key(text, index):
    """RFC 8941 §4.2.3.4: key = lcalpha *( lcalpha / DIGIT / "_" / "-" / "." )."""
    if index >= len(text) or text[index] not in _SF_LCALPHA:
        raise _SFError("key must start with a lowercase letter")
    index += 1
    while index < len(text) and (text[index] in _SF_LCALPHA
                                 or text[index] in _SF_DIGITS
                                 or text[index] in "_-."):
        index += 1
    return index


def _parse_integer(text, index):
    """RFC 8941 §4.2.4: sf-integer = ["-"] 1*15DIGIT."""
    start = index
    if index < len(text) and text[index] == "-":
        index += 1
        if index >= len(text) or text[index] not in _SF_DIGITS:
            raise _SFError("integer needs digits after minus sign")
    digits = 0
    while index < len(text) and text[index] in _SF_DIGITS:
        index += 1
        digits += 1
    if not 1 <= digits <= 15:
        raise _SFError("integer must have 1..15 digits")
    return int(text[start:index]), index


def _parse_decimal(text, index):
    """RFC 8941 §4.2.4: sf-decimal = ["-"] 1*12DIGIT "." 1*3DIGIT."""
    start = index
    if index < len(text) and text[index] == "-":
        index += 1
    int_digits = 0
    while index < len(text) and text[index] in _SF_DIGITS:
        index += 1
        int_digits += 1
    if not 1 <= int_digits <= 12:
        raise _SFError("decimal integer part must have 1..12 digits")
    if index >= len(text) or text[index] != ".":
        raise _SFError("expected decimal point")
    index += 1
    frac_digits = 0
    while index < len(text) and text[index] in _SF_DIGITS:
        index += 1
        frac_digits += 1
    if not 1 <= frac_digits <= 3:
        raise _SFError("decimal fraction must have 1..3 digits")
    return ("decimal", text[start:index]), index


def _parse_string(text, index):
    """RFC 8941 §4.2.5: quoted string; only \\\\ and \\" are valid escapes."""
    index += 1  # opening quote
    out = []
    while index < len(text):
        ch = text[index]
        if ch == "\\":
            index += 1
            if index >= len(text) or text[index] not in ('"', "\\"):
                raise _SFError("invalid string escape")
            out.append(text[index])
            index += 1
        elif ch == '"':
            return "".join(out), index + 1
        elif ch in _SF_STRING_CHAR:
            out.append(ch)
            index += 1
        else:
            raise _SFError("character not allowed in string")
    raise _SFError("unterminated string")


def _parse_token(text, index):
    """RFC 8941 §4.2.6: sf-token = ( ALPHA / "*" ) *( tchar / ":" / "/" )."""
    start = index
    if text[index] not in _SF_ALPHA and text[index] != "*":
        raise _SFError("token must start with ALPHA or '*'")
    index += 1
    while index < len(text) and (text[index] in _SF_TCHAR or text[index] in ":/"):
        index += 1
    return ("token", text[start:index]), index


def _parse_byte_sequence(text, index):
    """RFC 8941 §4.2.7: sf-binary = ":" *( base64 / "=" ) ":"."""
    index += 1  # opening colon
    start = index
    while index < len(text) and text[index] in _SF_B64ALPHA:
        index += 1
    if index >= len(text) or text[index] != ":":
        raise _SFError("unterminated byte sequence")
    return ("bytes", text[start:index]), index + 1


def _parse_boolean(text, index):
    """RFC 8941 §4.2.8: sf-boolean = "?" ( "0" / "1" )."""
    index += 1  # '?'
    if index >= len(text) or text[index] not in ("0", "1"):
        raise _SFError("boolean must be '?0' or '?1'")
    return text[index] == "1", index + 1


def _parse_bare_item(text, index):
    """RFC 8941 §4.2.3.1 dispatch on the first character."""
    if index >= len(text):
        raise _SFError("expected a bare item")
    ch = text[index]
    if ch in _SF_DIGITS or ch == "-":
        # Distinguish sf-integer from sf-decimal by look-ahead.
        probe = index + (1 if ch == "-" else 0)
        while probe < len(text) and text[probe] in _SF_DIGITS:
            probe += 1
        if probe < len(text) and text[probe] == ".":
            return _parse_decimal(text, index)
        return _parse_integer(text, index)
    if ch == '"':
        return _parse_string(text, index)
    if ch == ":":
        return _parse_byte_sequence(text, index)
    if ch == "?":
        return _parse_boolean(text, index)
    if ch in _SF_ALPHA or ch == "*":
        return _parse_token(text, index)
    raise _SFError("unexpected character for bare item")


def _parse_parameters(text, index, params):
    """RFC 8941 §4.2.3.2: parameters = *( ";" [ OWS ] key [ "=" bare-item ] )."""
    while index < len(text) and text[index] == ";":
        index += 1
        if index < len(text) and text[index] in _SF_OWS:
            index += 1
        key_start = index
        index = _parse_key(text, index)
        key = text[key_start:index]
        if key in params:
            raise _SFError("duplicate parameter name")
        value = True
        if index < len(text) and text[index] == "=":
            index += 1
            value, index = _parse_bare_item(text, index)
        params[key] = value
    return index


def _parse_item(text, index):
    """RFC 8941 §4.2.3: sf-item = bare-item parameters."""
    value, index = _parse_bare_item(text, index)
    params = {}
    index = _parse_parameters(text, index, params)
    return (value, params), index


def _parse_inner_list(text, index):
    """RFC 8941 §4.2.1.2: inner-list = "(" *SP [ sf-item *( 1*SP sf-item ) *SP ] ")" parameters."""
    index += 1  # '('
    items = []
    while True:
        while index < len(text) and text[index] == " ":
            index += 1
        if index < len(text) and text[index] == ")":
            index += 1
            break
        item, index = _parse_item(text, index)
        items.append(item)
        if index < len(text) and text[index] == " ":
            continue
        if index < len(text) and text[index] == ")":
            continue
        raise _SFError("inner-list members must be SP-separated")
    params = {}
    index = _parse_parameters(text, index, params)
    return ("inner-list", items, params), index


def parse_sf_dictionary(text):
    """Parse an sf-dictionary per RFC 8941 §4.2.2.

    Returns an ordered list of (key, (bare_item, parameters)) tuples.
    Raises _SFError on any grammar violation.
    """
    if not isinstance(text, str):
        raise _SFError("field value must be a string")
    index = 0
    if index < len(text) and text[index] == " ":  # optional leading SP
        index += 1
    members = []
    if index < len(text):
        while True:
            key_start = index
            index = _parse_key(text, index)
            key = text[key_start:index]
            if any(name == key for name, _ in members):
                raise _SFError("duplicate dictionary member")
            if index < len(text) and text[index] == "=":
                index += 1
                if index < len(text) and text[index] == "(":
                    value, index = _parse_inner_list(text, index)
                else:
                    value, index = _parse_item(text, index)
            else:
                # Bare member: value defaults to boolean true, but the
                # dict-member may still carry member-level parameters
                # (RFC 8941 §3.2: dict-member = sf-key [ "=" ... ] parameters).
                params = {}
                index = _parse_parameters(text, index, params)
                value = (True, params)
            members.append((key, value))
            while index < len(text) and text[index] in _SF_OWS:
                index += 1
            if index >= len(text):
                break
            if text[index] != ",":
                raise _SFError("dictionary members must be comma-separated")
            index += 1
            while index < len(text) and text[index] in _SF_OWS:
                index += 1
            if index >= len(text):
                raise _SFError("trailing comma in dictionary")
    if index != len(text):
        raise _SFError("trailing characters in field value")
    return members


def parse_priority_field(value):
    """Parse a Priority field value (RFC 9218 §4.1/§5).

    Returns a dict containing only the parameters that were present:
    "urgency" (int 0..7) and/or "incremental" (bool).  Unknown dictionary
    members and parameters are ignored, as required by RFC 9218 §4.1
    (recipients MUST ignore parameters they do not understand).

    Raises PriorityError(H3_GENERAL_PROTOCOL_ERROR) when the field value is
    not a valid sf-dictionary or a defined parameter has the wrong type or
    range (RFC 9218 §7: invalid field value inside a PRIORITY_UPDATE frame
    is a frame field error).
    """
    try:
        members = parse_sf_dictionary(value if value is not None else "")
    except _SFError as exc:
        raise PriorityError(H3_GENERAL_PROTOCOL_ERROR,
                            "invalid Priority field value: " + str(exc))
    found = {}
    for key, (bare, _params) in members:
        if key == "u":
            if isinstance(bare, bool) or not isinstance(bare, int):
                raise PriorityError(H3_GENERAL_PROTOCOL_ERROR,
                                    "urgency must be an sf-integer")
            if not URGENCY_MIN <= bare <= URGENCY_MAX:
                raise PriorityError(H3_GENERAL_PROTOCOL_ERROR,
                                    "urgency must be in 0..7 (RFC 9218 §4.2)")
            found["urgency"] = bare
        elif key == "i":
            if not isinstance(bare, bool):
                raise PriorityError(H3_GENERAL_PROTOCOL_ERROR,
                                    "incremental must be an sf-boolean")
            found["incremental"] = bare
        # Any other key: unknown member, ignore (RFC 9218 §4.1).
    return found


def priority_from_field(value, strict=False):
    """Backwards-compatible parsing entry point.

    strict=False (Priority request header, RFC 9218 §5.1): a malformed field
    or an out-of-range parameter makes the whole field fall back to defaults
    (empty dict), so one non-conforming client header cannot randomize the
    page's sending order.

    strict=True (PRIORITY_UPDATE frame payload, RFC 9218 §7): parsing
    failures surface as PriorityError(H3_GENERAL_PROTOCOL_ERROR).
    """
    try:
        return parse_priority_field(value if value is not None else "")
    except PriorityError:
        if strict:
            raise
        return {}


# ---------------------------------------------------------------------------
# Input validation (README: structural/value errors -> SCHEMA_ERROR).
# ---------------------------------------------------------------------------
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _validate(payload):
    if not isinstance(payload, dict):
        raise PriorityError(SCHEMA_ERROR, "top level must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise PriorityError(SCHEMA_ERROR, "name must be a non-empty string")
    events = payload.get("events")
    if not isinstance(events, list) or not events:
        raise PriorityError(SCHEMA_ERROR, "events must be a non-empty array")

    last_tick = None
    for pos, ev in enumerate(events):
        where = "events[%d]" % pos
        if not isinstance(ev, dict):
            raise PriorityError(SCHEMA_ERROR, where + " must be an object")
        op = ev.get("op")
        if op not in ("open", "update"):
            raise PriorityError(SCHEMA_ERROR, where + ".op must be open or update")
        at = ev.get("at")
        if not _is_int(at) or not TICK_MIN <= at <= TICK_MAX:
            raise PriorityError(SCHEMA_ERROR,
                                "%s.at must be an integer in %d..%d" % (where, TICK_MIN, TICK_MAX))
        if last_tick is not None and at < last_tick:
            raise PriorityError(SCHEMA_ERROR, where + ".at must not decrease")
        last_tick = at
        stream = ev.get("stream")
        if not _is_int(stream) or stream < 0:
            raise PriorityError(SCHEMA_ERROR, where + ".stream must be a non-negative integer")
        priority = ev.get("priority")
        if priority is not None and not isinstance(priority, str):
            raise PriorityError(SCHEMA_ERROR, where + ".priority must be a string")
        if op == "open":
            size = ev.get("size")
            if not _is_int(size) or not SIZE_MIN <= size <= SIZE_MAX:
                raise PriorityError(SCHEMA_ERROR,
                                    "%s.size must be an integer in %d..%d"
                                    % (where, SIZE_MIN, SIZE_MAX))
        elif not isinstance(priority, str):
            raise PriorityError(SCHEMA_ERROR, where + ".priority is required for update")
    return name, events


# ---------------------------------------------------------------------------
# RFC 9218 §10 scheduler with same-urgency incremental round-robin.
# ---------------------------------------------------------------------------
class Scheduler:
    def __init__(self):
        self.streams = {}
        # urgency -> deque of live incremental stream ids; the deque head is
        # always the next stream to serve (rotated after each send), so each
        # urgency independently remembers its last served stream.
        self._rr = {}
        # stream id -> parsed priority dict of the latest PRIORITY_UPDATE
        # that arrived before the stream was opened.
        self._buffered = {}
        self.updates = {"applied": 0, "buffered": 0, "ignored": 0}

    def open(self, ev, tick):
        sid = ev["stream"]
        if sid in self.streams:
            raise PriorityError(H3_STREAM_CREATION_ERROR,
                                "stream %d is already open" % sid)
        state = {"urgency": DEFAULT_URGENCY, "incremental": DEFAULT_INCREMENTAL,
                 "left": ev["size"], "opened_at": tick, "finished_at": None}
        header = ev.get("priority")
        if header is not None:
            # RFC 9218 §5.1: an invalid Priority header is ignored; defaults
            # stand instead of poisoning the scheduling order.
            state.update(priority_from_field(header, strict=False))
        if sid in self._buffered:
            # Buffered PRIORITY_UPDATE overrides the request header at open.
            state.update(self._buffered.pop(sid))
        self.streams[sid] = state
        if state["incremental"] and state["left"] > 0:
            self._rr.setdefault(state["urgency"], deque()).append(sid)

    def update(self, ev):
        sid = ev["stream"]
        # RFC 9218 §7.2: a request-stream PRIORITY_UPDATE may only target a
        # client-initiated bidirectional stream (HTTP/3 stream type 0x00,
        # i.e. ids with sid % 4 == 0); any other type is H3_ID_ERROR.
        if sid % 4 != 0:
            raise PriorityError(H3_ID_ERROR,
                                "stream %d is not a client-initiated bidirectional stream" % sid)
        parsed = priority_from_field(ev["priority"], strict=True)
        state = self.streams.get(sid)
        if state is None:
            # Target not opened yet: retain the most recent update (README).
            self._buffered[sid] = parsed
            self.updates["buffered"] += 1
            return
        if state["left"] == 0:
            # Target already fully sent: nothing left to reprioritize.
            self.updates["ignored"] += 1
            return
        self._detach(state, sid)
        # RFC 9218 §7: the update wholesale replaces the priority; parameters
        # absent from the new field value revert to their defaults.
        state["urgency"] = parsed.get("urgency", DEFAULT_URGENCY)
        state["incremental"] = parsed.get("incremental", DEFAULT_INCREMENTAL)
        if state["incremental"] and state["left"] > 0:
            self._rr.setdefault(state["urgency"], deque()).append(sid)
        self.updates["applied"] += 1

    def _detach(self, state, sid):
        if state["incremental"]:
            ring = self._rr.get(state["urgency"])
            if ring is not None and sid in ring:
                ring.remove(sid)

    def send(self, tick):
        live = [sid for sid, st in self.streams.items() if st["left"] > 0]
        if not live:
            return None
        min_urgency = min(self.streams[sid]["urgency"] for sid in live)
        peers = [sid for sid in live if self.streams[sid]["urgency"] == min_urgency]
        incremental = [sid for sid in peers if self.streams[sid]["incremental"]]
        if len(incremental) < len(peers):
            # RFC 9218 §10: at one urgency, non-incremental responses are
            # completed one at a time before any incremental response.
            sid = min(s for s in peers if not self.streams[s]["incremental"])
        else:
            # RFC 9218 §10: incremental responses are interleaved.  Rotate the
            # per-urgency ring so service round-robins and the last served
            # stream is remembered across ticks (and across other urgencies).
            ring = self._rr.setdefault(min_urgency, deque())
            for candidate in peers:
                if candidate not in ring:
                    ring.append(candidate)
            sid = ring.popleft()
            ring.append(sid)
        st = self.streams[sid]
        st["left"] -= 1
        if st["left"] == 0:
            st["finished_at"] = tick
            self._detach(st, sid)
        return sid

    def busy(self):
        return any(st["left"] > 0 for st in self.streams.values())


def evaluate_case(payload):
    name, events = _validate(payload)
    sched = Scheduler()
    timeline = []
    idx, tick = 0, 0
    while idx < len(events) or sched.busy():
        # README: first process every event with at == tick, in array order...
        while idx < len(events) and events[idx]["at"] <= tick:
            ev = events[idx]
            if ev["op"] == "open":
                sched.open(ev, tick)
            else:
                sched.update(ev)
            idx += 1
        # ...then send exactly one unit; null when nothing is live.
        timeline.append(sched.send(tick))
        tick += 1
    streams = [{"stream": sid, "urgency": st["urgency"], "incremental": st["incremental"],
                "opened_at": st["opened_at"], "finished_at": st["finished_at"]}
               for sid, st in sorted(sched.streams.items())]
    return {"name": name, "valid": True, "error": None, "timeline": timeline,
            "streams": streams, "updates": dict(sched.updates)}

