"""RFC 5321 SMTP session simulator.

Implements the documented command state machine (``INIT -> GREETED ->
IN_MAIL -> HAS_RCPT -> DATA -> GREETED`` plus ``CLOSED``), ESMTP parameter
validation for ``MAIL FROM``, recipient de-duplication / quota handling and
RFC 5321 section 4.5.2 DATA dot-unstuffing with size accounting.
"""

import re

from .paths import SmtpSchemaError, normalize_domain, parse_path

__all__ = ["run_session", "evaluate_case"]

DEFAULT_MAX_MESSAGE_BYTES = 65536
DEFAULT_MAX_RECIPIENTS = 100

_MAIL_RE = re.compile(r"^[ \t]*MAIL[ \t]+FROM:(?P<tail>.*)$", re.IGNORECASE)
_RCPT_RE = re.compile(r"^[ \t]*RCPT[ \t]+TO:(?P<tail>.*)$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"^[0-9]+$")
_BODY_VALUES = ("7BIT", "8BITMIME")


def _config_limits(config):
    """Validate the optional session config and return (max_bytes, max_rcpts)."""
    if config is None:
        return DEFAULT_MAX_MESSAGE_BYTES, DEFAULT_MAX_RECIPIENTS
    if not isinstance(config, dict):
        raise SmtpSchemaError("session config must be an object")
    max_bytes = config.get("max_message_bytes", DEFAULT_MAX_MESSAGE_BYTES)
    max_recipients = config.get("max_recipients", DEFAULT_MAX_RECIPIENTS)
    for name, value in (
        ("max_message_bytes", max_bytes),
        ("max_recipients", max_recipients),
    ):
        # bool is a subclass of int but must be rejected explicitly.
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise SmtpSchemaError("config.%s must be an integer >= 1" % name)
    return max_bytes, max_recipients


def _extract_bracketed_path(tail):
    """Extract the first ``<...>`` envelope path from a command tail.

    Returns ``(path_text, remainder)`` where ``path_text`` includes the angle
    brackets and ``remainder`` is everything after the closing ``>``.  The
    scan is quote/escape aware so a ``>`` inside a quoted local-part does not
    terminate the path early.  Returns ``None`` when no bracketed path exists.
    """
    n = len(tail)
    i = 0
    while i < n and tail[i] in " \t":
        i += 1
    if i >= n or tail[i] != "<":
        return None
    start = i
    i += 1
    in_quotes = False
    while i < n:
        ch = tail[i]
        if in_quotes:
            if ch == "\\":
                i += 2  # skip the escaped character
                continue
            if ch == '"':
                in_quotes = False
        elif ch == '"':
            in_quotes = True
        elif ch == ">":
            return tail[start:i + 1], tail[i + 1:]
        i += 1
    return None


def _parse_mail_params(param_text, max_message_bytes):
    """Validate ``key=value`` MAIL parameters.

    Returns ``(params, error_code)``; on success ``error_code`` is ``None``
    and ``params`` maps upper-cased keys to normalized wire values (the
    ``BODY`` value is upper-cased; ``SIZE`` stays the validated digit text).
    """
    params = {}
    seen = set()
    for token in param_text.split():
        if "=" not in token:
            return None, 501  # malformed parameter
        key, value = token.split("=", 1)
        if not key or value == "":
            return None, 501  # empty keyword or value
        key_u = key.upper()
        if key_u in seen:
            return None, 501  # duplicate parameter key
        seen.add(key_u)

        if key_u == "SIZE":
            if _DIGITS_RE.match(value) is None:
                return None, 501  # SIZE must be a non-negative integer
            if int(value) > max_message_bytes:
                return None, 552  # advertised size exceeds the configured limit
            params["SIZE"] = value
        elif key_u == "BODY":
            value_u = value.upper()
            if value_u not in _BODY_VALUES:
                return None, 501  # BODY must be 7BIT or 8BITMIME
            params["BODY"] = value_u
        else:
            return None, 555  # unknown ESMTP parameter
    return params, None


def run_session(lines, config=None):
    """Simulate one SMTP session over ``lines`` (one wire line each)."""
    max_message_bytes, max_recipients = _config_limits(config)

    state = "INIT"
    esmtp = False
    replies = []
    transactions = []
    current = None  # active mail transaction dict, or None
    data_lines = []  # dot-unstuffed body lines for the in-progress DATA

    for line in lines:
        # After QUIT the connection is closed: every line is a protocol error.
        if state == "CLOSED":
            replies.append({"line": line, "code": 503})
            continue

        # In DATA mode every line is message content until the lone ".".
        if state == "DATA":
            if line == ".":
                body = "\n".join(data_lines)
                size = sum(len(item.encode("utf-8")) + 2 for item in data_lines)
                if size > max_message_bytes:
                    # Oversized message: reject and drop the transaction.
                    replies.append({"line": line, "code": 552})
                else:
                    transactions.append({
                        "mail_from": current["mail_from"],
                        "rcpt_to": list(current["rcpt_to"]),
                        "esmtp_params": dict(current["params"]),
                        "body": body,
                        "bytes": size,
                    })
                    replies.append({"line": line, "code": 250})
                current = None
                data_lines = []
                state = "GREETED"
            else:
                # RFC 5321 section 4.5.2 dot-transparency: a leading "." is
                # the stuffing dot and is removed exactly once.
                data_lines.append(line[1:] if line.startswith(".") else line)
            continue

        parts = line.split()
        if not parts:
            replies.append({"line": line, "code": 500})
            continue
        command = parts[0].upper()

        if command in ("EHLO", "HELO"):
            # Exactly one domain / address-literal argument is required.
            if len(parts) != 2 or normalize_domain(parts[1]) is None:
                replies.append({"line": line, "code": 501})
                continue
            if command == "EHLO":
                esmtp = True
            else:
                esmtp = False
            # A greeting (re-)starts the session and cancels any pending
            # transaction left by a previous MAIL/RCPT sequence.
            current = None
            data_lines = []
            state = "GREETED"
            replies.append({"line": line, "code": 250})

        elif command == "MAIL":
            # MAIL is only accepted after a successful greeting.
            if state != "GREETED":
                replies.append({"line": line, "code": 503})
                continue
            match = _MAIL_RE.match(line)
            extracted = _extract_bracketed_path(match.group("tail")) if match else None
            if extracted is None:
                replies.append({"line": line, "code": 501})
                continue
            path_text, param_text = extracted
            path = parse_path(path_text, "mail_from")
            if not path["ok"]:
                replies.append({"line": line, "code": 501})
                continue
            if param_text.split() and not esmtp:
                # ESMTP parameters are only negotiated after EHLO; after a
                # plain HELO (or any non-ESMTP greeting) they are rejected.
                replies.append({"line": line, "code": 501})
                continue
            params, error_code = _parse_mail_params(param_text, max_message_bytes)
            if error_code is not None:
                replies.append({"line": line, "code": error_code})
                continue
            current = {
                "mail_from": path["normalized"],
                "rcpt_to": [],
                "rcpt_keys": [],
                "params": params,
            }
            state = "IN_MAIL"
            replies.append({"line": line, "code": 250})

        elif command == "RCPT":
            # RCPT follows MAIL and may be repeated while recipients exist.
            if state not in ("IN_MAIL", "HAS_RCPT"):
                replies.append({"line": line, "code": 503})
                continue
            match = _RCPT_RE.match(line)
            path = parse_path(match.group("tail").strip(), "rcpt_to") if match else None
            if path is None or not path["ok"]:
                replies.append({"line": line, "code": 501})
                continue
            # Dedup key: case-sensitive local-part, case-folded domain; the
            # domainless postmaster normalizes to the same lowercase key.
            key = (path["local_part"], path["domain"].lower())
            if key in current["rcpt_keys"]:
                replies.append({"line": line, "code": 250})
                state = "HAS_RCPT"
                continue
            if len(current["rcpt_to"]) >= max_recipients:
                # Quota exceeded for a *distinct* recipient; the transaction
                # itself stays alive so the client may continue.
                replies.append({"line": line, "code": 452})
                continue
            current["rcpt_to"].append(path["normalized"])
            current["rcpt_keys"].append(key)
            state = "HAS_RCPT"
            replies.append({"line": line, "code": 250})

        elif command == "DATA":
            if len(parts) != 1:
                replies.append({"line": line, "code": 501})  # DATA takes no args
                continue
            if state != "HAS_RCPT":
                replies.append({"line": line, "code": 503})
                continue
            state = "DATA"
            data_lines = []
            replies.append({"line": line, "code": 354})

        elif command == "RSET":
            if len(parts) != 1:
                replies.append({"line": line, "code": 501})  # RSET takes no args
                continue
            current = None
            data_lines = []
            # Without a greeting the session returns to INIT; otherwise the
            # greeting state (and ESMTP capability) is retained.
            state = "INIT" if state == "INIT" else "GREETED"
            replies.append({"line": line, "code": 250})

        elif command == "NOOP":
            replies.append({"line": line, "code": 250})

        elif command == "QUIT":
            state = "CLOSED"
            replies.append({"line": line, "code": 221})

        else:
            replies.append({"line": line, "code": 500})

    return {
        "final_state": state,
        "esmtp": esmtp,
        "unterminated_data": state == "DATA",
        "replies": replies,
        "transactions": transactions,
    }


def evaluate_case(case, default_name="case"):
    """Validate a JSON case object and evaluate all of its operations."""
    if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name"):
        name = case["name"]
    else:
        name = default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise SmtpSchemaError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise SmtpSchemaError("operation must be an object")
            kind = op.get("op")
            if kind == "parse_path":
                result = parse_path(op.get("raw"), op.get("role", "mail_from"))
                results.append({"op": "parse_path", **result})
            elif kind == "session":
                lines = op.get("lines")
                if not isinstance(lines, list) or not all(isinstance(item, str) for item in lines):
                    raise SmtpSchemaError("session operation requires 'lines' to be a list of strings")
                result = run_session(lines, op.get("config"))
                results.append({"op": "session", **result})
            else:
                raise SmtpSchemaError("unsupported operation op: %r" % (kind,))
        return {"name": name, "valid": True, "error": None, "results": results}
    except SmtpSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
