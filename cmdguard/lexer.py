"""Lexical command tokenizer for cmdguard.

Zero-dependency, POSIX-shell-inspired word scanner.  It turns a raw command
string into shell words while enforcing the deterministic lexical security
rules described in README.md:

* space / tab separate tokens; raw CR/LF outside single quotes are rejected;
* single quotes are completely literal;
* double quotes honour backslash-quote, backslash-backslash and backslash-dollar;
* unescaped dollar-paren / backtick constructs are substitution violations;
* unquoted / double-quoted dollar-NAME / dollar-brace-NAME undergo expansion
  only for names in the caller supplied allow-list;
* chain operators (pipe, double-pipe, semicolon, ampersand, double-ampersand)
  and redirections (gt, double-gt, lt) are rejected when unquoted;
* unterminated quotes and a dangling trailing backslash are rejected.

The scanner never re-scans text produced by environment expansion, so an
allow-listed variable whose value contains metacharacters cannot inject.
"""

import re


class GuardSchemaError(ValueError):
    """Raised on invalid case or policy schema."""


# --- Lexical violation codes -------------------------------------------------

CHAIN_OPERATOR_FORBIDDEN = "CHAIN_OPERATOR_FORBIDDEN"
REDIRECTION_FORBIDDEN = "REDIRECTION_FORBIDDEN"
COMMAND_SUBSTITUTION = "COMMAND_SUBSTITUTION"
UNCLOSED_QUOTE = "UNCLOSED_QUOTE"
DISALLOWED_ENV_VAR = "DISALLOWED_ENV_VAR"

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_DOUBLE_ESCAPABLE = frozenset(('"', "\\", "$", "`"))
_WHITESPACE_SEPARATORS = frozenset((" ", "\t"))
_NEWLINES = frozenset(("\n", "\r"))


class _CommandLexer:
    """Char-by-char scanner with explicit quote state."""

    def __init__(self, command, env=None, allowed_env_keys=None):
        self.s = command
        self.n = len(command)
        self.env = env if isinstance(env, dict) else {}
        self.allowed = set(allowed_env_keys or ())
        self.tokens = []
        self.errors = []
        self.buf = []
        self.started = False
        self.quote = None  # None | "'" | '"'
        self.i = 0

    # -- helpers --------------------------------------------------------------

    def add_error(self, code):
        if code not in self.errors:
            self.errors.append(code)

    def emit(self, text):
        """Append a literal chunk to the current token."""
        self.buf.append(text)
        self.started = True

    def flush(self):
        """Push the current buffer as one token (if a word was started)."""
        if self.started:
            self.tokens.append("".join(self.buf))
            self.buf = []
            self.started = False

    def expand_name(self, name, raw_reference):
        if name in self.allowed:
            value = self.env.get(name, "")
            if not isinstance(value, str):
                value = str(value)
            # Expanded text is appended verbatim and never re-scanned.
            self.emit(value)
        else:
            self.add_error(DISALLOWED_ENV_VAR)
            # Keep the original reference in the argv so the report is
            # lossless; the audit decision is deny regardless.
            self.emit(raw_reference)

    # -- scanner states -------------------------------------------------------

    def scan_single(self, ch):
        # Inside single quotes every character is literal, including
        # backslashes, dollar signs, backticks and operators.
        if ch == "'":
            self.quote = None
            self.i += 1
        else:
            self.emit(ch)
            self.i += 1

    def scan_double(self, ch):
        if ch == '"':
            self.quote = None
            self.i += 1
            return
        if ch in _NEWLINES:
            # Newlines are rejected unless fully inside single quotes.
            self.add_error(CHAIN_OPERATOR_FORBIDDEN)
            self.emit(ch)
            self.i += 1
            return
        if ch == "\\":
            if self.i + 1 >= self.n:
                # Dangling trailing backslash.
                self.add_error(UNCLOSED_QUOTE)
                self.i += 1
                return
            nxt = self.s[self.i + 1]
            if nxt in _DOUBLE_ESCAPABLE:
                self.emit(nxt)
                self.i += 2
                return
            # A backslash before any other character stays literal.
            self.emit("\\")
            self.i += 1
            return
        if ch == "$":
            self.scan_dollar()
            return
        if ch == "`":
            self.add_error(COMMAND_SUBSTITUTION)
            self.i += 1
            return
        self.emit(ch)
        self.i += 1

    def scan_dollar(self):
        """Handle dollar-NAME, dollar-brace-NAME and dollar-paren."""
        i = self.i
        s = self.s

        if i + 1 < self.n and s[i + 1] == "(":
            self.add_error(COMMAND_SUBSTITUTION)
            # Consume the dollar-paren introducer; the remainder is scanned
            # by the surrounding state machine (its exact words are irrelevant
            # once this violation is recorded).
            self.i = i + 2
            return

        if i + 1 < self.n and s[i + 1] == "{":
            end = s.find("}", i + 2)
            if end != -1:
                name = s[i + 2:end]
                if _IDENT_RE.fullmatch(name):
                    self.expand_name(name, s[i:end + 1])
                    self.i = end + 1
                    return
                # Malformed / non-identifier brace body: treat literally.
                self.emit(s[i:end + 1])
                self.i = end + 1
                return
            # Unterminated dollar-brace: fall through to a literal dollar.
            self.emit("$")
            self.i = i + 1
            return

        match = _IDENT_RE.match(s, i + 1)
        if match:
            name = match.group(0)
            self.expand_name(name, s[i:match.end()])
            self.i = match.end()
            return

        # Dollar followed by a non-identifier (e.g. $1, $?, $$) is literal.
        self.emit("$")
        self.i = i + 1

    def scan_unquoted(self, ch):
        if ch == "'":
            self.quote = "'"
            self.started = True
            self.i += 1
            return
        if ch == '"':
            self.quote = '"'
            self.started = True
            self.i += 1
            return
        if ch in _WHITESPACE_SEPARATORS:
            self.flush()
            self.i += 1
            return
        if ch in _NEWLINES:
            self.add_error(CHAIN_OPERATOR_FORBIDDEN)
            self.flush()
            self.i += 1
            return
        if ch == "\\":
            if self.i + 1 >= self.n:
                self.add_error(UNCLOSED_QUOTE)
                self.i += 1
                return
            # An escaped next character is always literal.
            self.emit(self.s[self.i + 1])
            self.i += 2
            return
        if ch == "$":
            self.scan_dollar()
            return
        if ch == "`":
            self.add_error(COMMAND_SUBSTITUTION)
            self.i += 1
            return
        if ch == "|":
            self.add_error(CHAIN_OPERATOR_FORBIDDEN)
            if self.i + 1 < self.n and self.s[self.i + 1] == "|":
                self.i += 2
            else:
                self.i += 1
            self.flush()
            return
        if ch == "&":
            self.add_error(CHAIN_OPERATOR_FORBIDDEN)
            if self.i + 1 < self.n and self.s[self.i + 1] == "&":
                self.i += 2
            else:
                self.i += 1
            self.flush()
            return
        if ch == ";":
            self.add_error(CHAIN_OPERATOR_FORBIDDEN)
            self.i += 1
            self.flush()
            return
        if ch == ">":
            self.add_error(REDIRECTION_FORBIDDEN)
            if self.i + 1 < self.n and self.s[self.i + 1] == ">":
                self.i += 2
            else:
                self.i += 1
            self.flush()
            return
        if ch == "<":
            self.add_error(REDIRECTION_FORBIDDEN)
            if self.i + 1 < self.n and self.s[self.i + 1] == "<":
                self.i += 2
            else:
                self.i += 1
            self.flush()
            return

        self.emit(ch)
        self.i += 1

    def run(self):
        while self.i < self.n:
            ch = self.s[self.i]
            if self.quote == "'":
                self.scan_single(ch)
            elif self.quote == '"':
                self.scan_double(ch)
            else:
                self.scan_unquoted(ch)

        if self.quote is not None:
            self.add_error(UNCLOSED_QUOTE)
        self.flush()
        return self.tokens, self.errors


def tokenize_command(command, env=None, allowed_env_keys=None):
    """Tokenize *command* into shell words.

    Returns ``{"ok": bool, "argv": list[str], "errors": list[str]}`` where
    ``errors`` contains deduplicated lexical violation codes in first-seen
    order.  Raises :class:`GuardSchemaError` when *command* is not a string.
    """
    if not isinstance(command, str):
        raise GuardSchemaError("command must be a string")
    lexer = _CommandLexer(command, env=env, allowed_env_keys=allowed_env_keys)
    argv, errors = lexer.run()
    return {"ok": not errors, "argv": argv, "errors": errors}
