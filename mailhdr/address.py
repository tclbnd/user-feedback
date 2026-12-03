"""RFC 5322 mailbox/group address parser and message router.

Implements RFC 5322 sections 3.2.2 (comments), 3.2.4 (quoted strings) and
3.4 (address specification), plus RFC 2047 section 5 display-name
decoding, using a hand written tokenizer and recursive descent parser
with no third-party dependencies.
"""
import base64
import binascii

from .headers import (
    MailHeaderError,
    WSP,
    decode_encoded_words,
    decode_word_atom,
    unfold_headers,
)

# RFC 5322 atext: printable specials that remain unquoted in atoms.
_ATEXT = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    "0123456789!#$%&'*+-/=?^_`{|}~"
)
_SPECIALS = set("()<>[]:;@\\,.\"")
_HNAME_CHARS = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"
)


def tokenize_address(value):
    """Tokenize an RFC 5322 address header value.

    Produces ``(kind, text)`` tuples where kind is one of ``atom``,
    ``qstr`` (text is the unescaped logical content), ``dlit`` (text is
    the raw content between the brackets), ``comment`` or a one-character
    special token.  Whitespace is dropped; comments nest and support
    backslash escapes.
    """
    if not isinstance(value, str):
        raise MailHeaderError("address header value must be str")
    tokens = []
    length = len(value)
    pos = 0
    while pos < length:
        ch = value[pos]
        if ch in WSP:
            pos += 1
            continue
        if ch == "(":
            depth = 1
            pos += 1
            while pos < length and depth:
                cur = value[pos]
                if cur == "\\":
                    if pos + 1 >= length:
                        raise MailHeaderError(
                            "dangling backslash escape in comment"
                        )
                    pos += 2
                elif cur == "(":
                    depth += 1
                    pos += 1
                elif cur == ")":
                    depth -= 1
                    pos += 1
                else:
                    pos += 1
            if depth:
                raise MailHeaderError("unclosed comment")
            tokens.append(("comment", None))
        elif ch == '"':
            pos += 1
            chars = []
            closed = False
            while pos < length:
                cur = value[pos]
                if cur == "\\":
                    if pos + 1 >= length:
                        raise MailHeaderError(
                            "dangling backslash escape in quoted string"
                        )
                    chars.append(value[pos + 1])
                    pos += 2
                elif cur == '"':
                    pos += 1
                    closed = True
                    break
                elif ord(cur) < 0x20 or ord(cur) > 0x7E:
                    raise MailHeaderError(
                        "quoted string contains non-ASCII or control data"
                    )
                else:
                    chars.append(cur)
                    pos += 1
            if not closed:
                raise MailHeaderError("unclosed quoted string")
            tokens.append(("qstr", "".join(chars)))
        elif ch == "[":
            end = value.find("]", pos + 1)
            if end == -1:
                raise MailHeaderError("unclosed domain literal")
            inner = value[pos + 1:end]
            if not inner:
                raise MailHeaderError("empty domain literal")
            for cur in inner:
                if cur in "[]\\" or ord(cur) < 0x20 or ord(cur) > 0x7E:
                    raise MailHeaderError(
                        "illegal character in domain literal"
                    )
            tokens.append(("dlit", "[" + inner + "]"))
            pos = end + 1
        elif ch in _SPECIALS:
            tokens.append((ch, ch))
            pos += 1
        elif ch == "\\":
            raise MailHeaderError("backslash outside quoted string or comment")
        elif 0x21 <= ord(ch) <= 0x7E:
            start = pos
            while pos < length:
                cur = value[pos]
                if cur in WSP or cur in _SPECIALS or cur == "[":
                    break
                if ord(cur) < 0x21 or ord(cur) > 0x7E:
                    raise MailHeaderError(
                        "non-ASCII or control character in address atom"
                    )
                pos += 1
            tokens.append(("atom", value[start:pos]))
        else:
            raise MailHeaderError(
                "non-ASCII or control character in address header"
            )
    return tokens


def _quote_local(value):
    """Re-quote a logical local-part for an RFC 5322 quoted-string."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped + '"'


def _render_phrase(phrase_tokens):
    """Build a display-name / group-name from raw phrase tokens.

    Encoded-word atoms are decoded per RFC 2047; LWS between adjacent
    encoded-words is discarded.  Quoted segments stay literal and phrase
    pieces are joined with a single space.
    """
    parts = []
    current = ""
    current_ew = False
    for kind, text in phrase_tokens:
        if kind == "comment":
            continue
        if kind == "atom":
            decoded = decode_word_atom(text)
            if decoded is not None:
                if current_ew:
                    current += decoded
                else:
                    if current:
                        parts.append(current)
                    current = decoded
                current_ew = True
            else:
                if current:
                    current += " " + text
                else:
                    current = text
                current_ew = False
        elif kind == "qstr":
            if current:
                parts.append(current)
            current = text
            current_ew = False
        elif kind == ".":
            current += "."
            current_ew = False
        else:  # pragma: no cover - parser only passes phrase tokens
            raise MailHeaderError("unexpected token in phrase: " + kind)
    if current:
        parts.append(current)
    return " ".join(parts)


class _AddressParser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset=0):
        idx = self.pos + offset
        if idx < len(self.tokens):
            return self.tokens[idx]
        return None

    def take(self):
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def skip_comments(self):
        while self.peek() is not None and self.peek()[0] == "comment":
            self.pos += 1

    def expect(self, kind):
        self.skip_comments()
        token = self.peek()
        if token is None or token[0] != kind:
            raise MailHeaderError("expected " + kind + " in address")
        return self.take()

    # -- top level -------------------------------------------------------
    def parse_address_list(self):
        mailboxes = []
        groups = []
        self.skip_comments()
        if self.peek() is None:
            return mailboxes, groups
        while True:
            self.skip_comments()
            if self.peek() is None:
                break
            colon_at = self._find_phrase_colon()
            if colon_at is not None:
                self._parse_group(colon_at, mailboxes, groups)
            else:
                mailboxes.append(self._parse_mailbox())
            self.skip_comments()
            token = self.peek()
            if token is None:
                break
            if token[0] != ",":
                raise MailHeaderError(
                    "expected comma between addresses, got " + token[0]
                )
            self.take()
            self.skip_comments()
            # A comma must be followed by another address entry.
            if self.peek() is None:
                raise MailHeaderError("empty address element after comma")
        return mailboxes, groups

    def _find_phrase_colon(self):
        """Return index of a ':' terminating this entry's phrase, if any."""
        scan = self.pos
        while scan < len(self.tokens):
            kind = self.tokens[scan][0]
            if kind in (",", ";"):
                return None
            if kind == ":":
                return scan
            if kind in ("<", ">"):
                return None
            scan += 1
        return None

    # -- groups ----------------------------------------------------------
    def _parse_group(self, colon_at, mailboxes, groups):
        phrase = self.tokens[self.pos:colon_at]
        name = _render_phrase(phrase)
        if not name:
            raise MailHeaderError("group display-name must not be empty")
        self.pos = colon_at + 1  # consume phrase and ':'
        members = []
        self.skip_comments()
        if self.peek() is not None and self.peek()[0] == ";":
            self.take()
        else:
            while True:
                self.skip_comments()
                token = self.peek()
                if token is None:
                    raise MailHeaderError(
                        "unclosed group: missing terminating semicolon"
                    )
                if token[0] == ";":
                    self.take()
                    break
                if self._find_phrase_colon() is not None:
                    raise MailHeaderError("nested groups are not allowed")
                members.append(self._parse_mailbox())
                self.skip_comments()
                token = self.peek()
                if token is None:
                    raise MailHeaderError(
                        "unclosed group: missing terminating semicolon"
                    )
                if token[0] == ";":
                    self.take()
                    break
                if token[0] != ",":
                    raise MailHeaderError(
                        "expected comma or semicolon in group"
                    )
                self.take()
                self.skip_comments()
                if self.peek() is not None and self.peek()[0] == ";":
                    raise MailHeaderError("empty address element after comma")
        for mb in members:
            mb["group"] = name
            mailboxes.append(mb)
        groups.append(
            {"name": name, "addresses": [mb["address"] for mb in members]}
        )

    # -- mailboxes -------------------------------------------------------
    def _parse_mailbox(self):
        start = self.pos
        colon_at = self._find_phrase_colon()
        if colon_at is not None:
            raise MailHeaderError("nested groups are not allowed")

        angle_at = None
        scan = self.pos
        while scan < len(self.tokens):
            kind = self.tokens[scan][0]
            if kind in (",", ";"):
                break
            if kind == "<":
                angle_at = scan
                break
            scan += 1

        if angle_at is not None:
            phrase = self.tokens[self.pos:angle_at]
            display = _render_phrase(phrase)
            self.pos = angle_at
            self.take()  # '<'
            local_part, quoted, address = self._parse_addr_spec_body(angle=True)
            self.expect(">")
            self.skip_comments()
            token = self.peek()
            if token is not None and token[0] not in (",", ";"):
                raise MailHeaderError(
                    "trailing tokens after angle-addr: " + token[0]
                )
            return self._make_mailbox(
                display, address, local_part, quoted, None
            )

        # Bare addr-spec: local-part phrase until '@'.
        phrase_tokens = []
        while True:
            self.skip_comments()
            token = self.peek()
            if token is None:
                raise MailHeaderError(
                    "invalid address element: "
                    + " ".join(t[0] for t in self.tokens[start:])
                )
            if token[0] == "@":
                break
            if token[0] in (",", ";", "<", ">", ":", "[", "]"):
                raise MailHeaderError("invalid bare address specification")
            phrase_tokens.append(self.take())
        local_part, quoted, address = self._parse_addr_spec_body(
            angle=False, phrase_tokens=phrase_tokens
        )
        return self._make_mailbox("", address, local_part, quoted, None)

    def _parse_addr_spec_body(self, angle, phrase_tokens=None):
        """Parse local-part @ domain starting with the local tokens."""
        if angle:
            local_tokens = []
            self.skip_comments()
            while True:
                token = self.peek()
                if token is None:
                    raise MailHeaderError(
                        "unclosed angle-addr: missing local-part and '>'"
                    )
                if token[0] == "@":
                    break
                if token[0] in (",", ";", "<", ">", ":"):
                    raise MailHeaderError(
                        "invalid local-part in angle-addr"
                    )
                local_tokens.append(self.take())
        else:
            local_tokens = phrase_tokens
        local_part, quoted = self._parse_local(local_tokens)
        self.expect("@")
        domain = self._parse_domain()
        if quoted:
            address = _quote_local(local_part) + "@" + domain
        else:
            address = local_part + "@" + domain
        return local_part, quoted, address

    def _parse_local(self, local_tokens):
        """Return ``(logical_local_part, was_quoted)``.

        Comments are permitted between dot-atom tokens (RFC 5322 allows
        CFWS around the dots and atoms) but never inside a quoted form.
        """
        meaningful = [t for t in local_tokens if t[0] != "comment"]
        if not meaningful:
            raise MailHeaderError("empty local-part")
        if len(meaningful) == 1 and meaningful[0][0] == "qstr":
            content = meaningful[0][1]
            if not content:
                raise MailHeaderError("empty quoted local-part")
            if len(local_tokens) != 1:
                raise MailHeaderError(
                    "comments cannot wrap a quoted local-part token mix"
                )
            return content, True
        # Dot-atom: atom ('.' atom)*, no empty labels or stray dots;
        # CFWS comments may sit between any two tokens.
        atoms = []
        saw_dot = False
        for kind, text in local_tokens:
            if kind == "comment":
                continue
            if kind == ".":
                if saw_dot or not atoms:
                    raise MailHeaderError(
                        "invalid dot placement in local-part"
                    )
                saw_dot = True
                continue
            if kind != "atom" or not text:
                raise MailHeaderError(
                    "local-part must be dot-atom or quoted-string"
                )
            for ch in text:
                if ch not in _ATEXT:
                    raise MailHeaderError(
                        "illegal character in local-part atom"
                    )
            atoms.append(text)
            saw_dot = False
        if saw_dot:
            raise MailHeaderError("trailing dot in local-part")
        return ".".join(atoms), False

    def _parse_domain(self):
        self.skip_comments()
        token = self.peek()
        if token is None:
            raise MailHeaderError("missing domain after '@'")
        if token[0] == "dlit":
            self.take()
            return token[1]
        labels = []
        while True:
            self.skip_comments()
            token = self.peek()
            if token is None or token[0] != "atom":
                raise MailHeaderError("invalid domain")
            label = self.take()[1]
            if (
                len(label) > 63
                or not label
                or label[0] == "-"
                or label[-1] == "-"
                or any(ch not in _HNAME_CHARS for ch in label)
            ):
                raise MailHeaderError("invalid domain label: " + label)
            labels.append(label.lower())
            self.skip_comments()
            nxt = self.peek()
            if nxt is not None and nxt[0] == ".":
                self.take()
                self.skip_comments()
                if self.peek() is None or self.peek()[0] != "atom":
                    raise MailHeaderError("trailing dot in domain")
                continue
            break
        self.skip_comments()
        return ".".join(labels)

    @staticmethod
    def _make_mailbox(display, address, local_part, quoted, group):
        return {
            "display_name": display,
            "address": address,
            "local_part": local_part,
            "domain": address.rsplit("@", 1)[1],
            "group": group,
        }


def parse_addresses(value):
    """Parse an RFC 5322 address-list into mailboxes and groups."""
    tokens = tokenize_address(value)
    parser = _AddressParser(tokens)
    mailboxes, groups = parser.parse_address_list()
    return {"mailboxes": mailboxes, "groups": groups}


def _load_raw(op_obj):
    has_raw = "raw" in op_obj
    has_b64 = "raw_b64" in op_obj
    if has_raw and has_b64:
        raise MailHeaderError("provide only one of raw or raw_b64")
    if has_raw:
        if not isinstance(op_obj["raw"], str):
            raise MailHeaderError("raw must be str")
        return op_obj["raw"]
    if has_b64:
        if not isinstance(op_obj["raw_b64"], str):
            raise MailHeaderError("raw_b64 must be str")
        try:
            return base64.b64decode(
                op_obj["raw_b64"], validate=True
            ).decode("latin-1")
        except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
            raise MailHeaderError("invalid raw_b64 payload") from exc
    raise MailHeaderError("raw or raw_b64 str is required")


def route_message(raw_text, routes, default_target="default"):
    """Unfold a header block and route To/Cc recipients via rule table."""
    headers = unfold_headers(raw_text)
    subject = ""
    mailboxes = []
    groups = []
    for header in headers:
        lname = header["name"].lower()
        if lname == "subject" and not subject:
            subject = decode_encoded_words(
                header["value"], strict_words=False
            )["text"]
        elif lname in ("to", "cc"):
            parsed = parse_addresses(header["value"])
            mailboxes.extend(parsed["mailboxes"])
            groups.extend(parsed["groups"])

    seen = set()
    recipients = []
    targets = {}
    for mb in mailboxes:
        if mb["address"] in seen:
            continue
        seen.add(mb["address"])
        chosen = default_target
        for rule in routes:
            domain_ok = "domain" not in rule or (
                rule["domain"].lower() == mb["domain"]
            )
            group_ok = "group" not in rule or rule["group"] == mb["group"]
            if domain_ok and group_ok:
                chosen = rule["target"]
                break
        recipient = dict(mb)
        recipient["target"] = chosen
        recipients.append(recipient)
        targets.setdefault(chosen, []).append(mb["address"])
    return {
        "subject": subject,
        "recipients": recipients,
        "groups": groups,
        "targets": targets,
    }


def _require_str(obj, key):
    if key not in obj or not isinstance(obj[key], str):
        raise MailHeaderError(key + " must be a non-missing str")


def evaluate_case(case, default_name="case"):
    """Validate a case object schema and execute its operations."""
    if not isinstance(case, dict):
        return {
            "name": default_name,
            "valid": False,
            "error": "case must be an object",
            "results": [],
        }
    name = case.get("name") or default_name
    if not isinstance(name, str):
        name = str(name)
    operations = case.get("operations")
    if not isinstance(operations, list) or not operations:
        return {
            "name": name,
            "valid": False,
            "error": "operations must be a non-empty list",
            "results": [],
        }
    results = []
    try:
        for op_obj in operations:
            if not isinstance(op_obj, dict) or not isinstance(
                op_obj.get("op"), str
            ):
                raise MailHeaderError("each operation needs a string op")
            op = op_obj["op"]
            if op == "unfold":
                raw_text = _load_raw(op_obj)
                try:
                    results.append(
                        {
                            "op": "unfold",
                            "ok": True,
                            "headers": unfold_headers(raw_text),
                            "error": None,
                        }
                    )
                except MailHeaderError as exc:
                    results.append(
                        {
                            "op": "unfold",
                            "ok": False,
                            "headers": [],
                            "error": str(exc),
                        }
                    )
            elif op == "decode_words":
                _require_str(op_obj, "text")
                strict_words = op_obj.get("strict_words", False)
                if not isinstance(strict_words, bool):
                    raise MailHeaderError("strict_words must be bool")
                try:
                    res = decode_encoded_words(
                        op_obj["text"], strict_words=strict_words
                    )
                    results.append(
                        {
                            "op": "decode_words",
                            "ok": True,
                            "text": res["text"],
                            "invalid_words": res["invalid_words"],
                            "error": None,
                        }
                    )
                except MailHeaderError as exc:
                    results.append(
                        {
                            "op": "decode_words",
                            "ok": False,
                            "text": "",
                            "invalid_words": [],
                            "error": str(exc),
                        }
                    )
            elif op == "parse_addresses":
                _require_str(op_obj, "value")
                try:
                    res = parse_addresses(op_obj["value"])
                    results.append(
                        {
                            "op": "parse_addresses",
                            "ok": True,
                            "mailboxes": res["mailboxes"],
                            "groups": res["groups"],
                            "error": None,
                        }
                    )
                except MailHeaderError as exc:
                    results.append(
                        {
                            "op": "parse_addresses",
                            "ok": False,
                            "mailboxes": [],
                            "groups": [],
                            "error": str(exc),
                        }
                    )
            elif op == "route":
                raw_text = _load_raw(op_obj)
                routes = op_obj.get("routes")
                if not isinstance(routes, list):
                    raise MailHeaderError("routes must be a list")
                for rule in routes:
                    if not isinstance(rule, dict) or not isinstance(
                        rule.get("target"), str
                    ):
                        raise MailHeaderError(
                            "each route rule needs a string target"
                        )
                    if "domain" in rule and not isinstance(
                        rule["domain"], str
                    ):
                        raise MailHeaderError("route domain must be str")
                    if "group" in rule and not isinstance(rule["group"], str):
                        raise MailHeaderError("route group must be str")
                default_target = op_obj.get("default_target", "default")
                if not isinstance(default_target, str):
                    raise MailHeaderError("default_target must be str")
                try:
                    res = route_message(
                        raw_text, routes, default_target=default_target
                    )
                    results.append(
                        {
                            "op": "route",
                            "ok": True,
                            "subject": res["subject"],
                            "recipients": res["recipients"],
                            "groups": res["groups"],
                            "targets": res["targets"],
                            "error": None,
                        }
                    )
                except MailHeaderError as exc:
                    results.append(
                        {
                            "op": "route",
                            "ok": False,
                            "subject": "",
                            "recipients": [],
                            "groups": [],
                            "targets": {},
                            "error": str(exc),
                        }
                    )
            else:
                raise MailHeaderError("unknown op: " + op)
    except MailHeaderError as exc:
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "results": [],
        }
    return {"name": name, "valid": True, "error": None, "results": results}
