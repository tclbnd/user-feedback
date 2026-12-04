"""PostgreSQL DDL migration lock and rewrite auditor.

Implements the contract described in README.md: PostgreSQL 14+ DDL lock
levels, table-rewrite rules, per-statement risk codes and transaction
lock accumulation.
"""
from __future__ import annotations

import re


class DdlAuditError(ValueError):
    """Raised when SQL syntax, transaction nesting, or schema is invalid."""


# ---------------------------------------------------------------------------
# Lock levels (strictly increasing strength, per README contract)
# ---------------------------------------------------------------------------

LOCK_LEVELS = [
    "SHARE UPDATE EXCLUSIVE",
    "SHARE",
    "SHARE ROW EXCLUSIVE",
    "ACCESS EXCLUSIVE",
]

_SUE, _SHARE, _SRE, _AE = LOCK_LEVELS


def _stronger(a: str, b: str) -> str:
    return LOCK_LEVELS[max(LOCK_LEVELS.index(a), LOCK_LEVELS.index(b))]


def _merge_lock(locks: dict, table: str, level: str) -> None:
    locks[table] = _stronger(locks[table], level) if table in locks else level


def _sorted_locks(locks: dict) -> dict:
    return {k: locks[k] for k in sorted(locks)}


# ---------------------------------------------------------------------------
# Lexer: strip comments, split statements on top-level semicolons
# ---------------------------------------------------------------------------

def split_statements(sql: str) -> list[str]:
    """Split *sql* into statements, stripping SQL comments.

    Handles ``--`` line comments, ``/* ... */`` block comments, single
    quoted literals (with ``''`` escapes) and double quoted identifiers
    (with ``""`` escapes).  Semicolons inside comments or quotes do not
    terminate a statement.  Raises :class:`DdlAuditError` on unterminated
    quotes or block comments.
    """
    if not isinstance(sql, str):
        raise DdlAuditError("sql must be a string")
    stmts: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    state = None  # None | "'" (literal) | '"' (quoted identifier)
    while i < n:
        c = sql[i]
        if state is None:
            if c == "-" and sql.startswith("--", i):
                j = sql.find("\n", i + 2)
                i = n if j == -1 else j + 1
                buf.append(" ")
            elif c == "/" and sql.startswith("/*", i):
                j = sql.find("*/", i + 2)
                if j == -1:
                    raise DdlAuditError("unterminated block comment")
                i = j + 2
                buf.append(" ")
            elif c == "'":
                state = "'"
                buf.append(c)
                i += 1
            elif c == '"':
                state = '"'
                buf.append(c)
                i += 1
            elif c == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    stmts.append(stmt)
                buf = []
                i += 1
            else:
                buf.append(c)
                i += 1
        else:
            if c == state:
                if i + 1 < n and sql[i + 1] == state:
                    buf.append(state + state)
                    i += 2
                    continue
                state = None
            buf.append(c)
            i += 1
    if state == "'":
        raise DdlAuditError("unterminated string literal")
    if state == '"':
        raise DdlAuditError("unterminated quoted identifier")
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


# ---------------------------------------------------------------------------
# Identifiers, types and small lexical helpers
# ---------------------------------------------------------------------------

_QUOTED_IDENT = r'"(?:[^"]|"")*"'
_IDENT = r'(?:' + _QUOTED_IDENT + r'|[A-Za-z_][\w$]*)'
_QUALIFIED = _IDENT + r'(?:\s*\.\s*' + _IDENT + r')?'


def _norm_ident(token: str) -> str:
    token = token.strip()
    if token.startswith('"') and token.endswith('"') and len(token) >= 2:
        return token[1:-1].replace('""', '"').lower()
    return token.lower()


def _norm_name(token: str) -> str:
    """Normalize a possibly schema-qualified name to lowercase."""
    return ".".join(_norm_ident(part) for part in token.split("."))


def _blank_literals(text: str) -> str:
    """Replace string literals with spaces so keywords inside them are inert."""
    return re.sub(r"'(?:[^']|'')*'", " ", text)


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split *text* on *sep* occurring outside quotes and parentheses."""
    parts, buf, depth = [], [], 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if text[j] == c:
                    if j + 1 < n and text[j + 1] == c:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            buf.append(text[i:j])
            i = j
        elif c == "(":
            depth += 1
            buf.append(c)
            i += 1
        elif c == ")":
            depth -= 1
            buf.append(c)
            i += 1
        elif c == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
            i += 1
        else:
            buf.append(c)
            i += 1
    parts.append("".join(buf))
    return parts


_COLUMN_CONSTRAINT_START = {
    "default", "not", "null", "constraint", "primary", "unique",
    "check", "references", "generated", "collate",
}
_WORD_RE = re.compile(r"[A-Za-z_]+")


def _split_type_and_constraints(text: str) -> tuple[str, str]:
    """Split a column definition tail into (type text, constraint text)."""
    depth = 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            i += 1
            while i < n:
                if text[i] == c:
                    if i + 1 < n and text[i + 1] == c:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0 and (c.isalpha() or c == "_"):
            m = _WORD_RE.match(text, i)
            if m.group(0).lower() in _COLUMN_CONSTRAINT_START:
                return text[:i].strip(), text[i:].strip()
            i = m.end()
            continue
        i += 1
    return text.strip(), ""


_TYPE_ALIASES = {
    "integer": "int",
    "int4": "int",
    "int8": "bigint",
    "int2": "smallint",
    "character varying": "varchar",
    "character": "char",
    "bpchar": "char",
    "double precision": "float8",
    "timestamp with time zone": "timestamptz",
    "timestamp without time zone": "timestamp",
}
_CHAR_FAMILY = {"varchar", "char", "text"}


def _norm_type(type_text: str) -> tuple[str, int | None]:
    t = re.sub(r"\s+", " ", type_text.strip().lower())
    length = None
    m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", t)
    if m:
        base = m.group(1).strip()
        params = [p.strip() for p in m.group(2).split(",")]
        if params and params[0].isdigit():
            length = int(params[0])
    else:
        base = t
    base = _TYPE_ALIASES.get(base, base)
    return base, length


def _binary_compatible(old: tuple[str, int | None], new: tuple[str, int | None]) -> bool:
    """Whether ALTER COLUMN TYPE from *old* to *new* avoids a table rewrite."""
    ob, ol = old
    nb, nl = new
    if ob == nb and ol == nl:
        return True
    if ob in _CHAR_FAMILY and nb in _CHAR_FAMILY:
        # Widening inside the character family (incl. to TEXT) is binary
        # compatible; narrowing or unbounded -> bounded is not.
        if nb == "text":
            return True
        if nl is None:
            return ol is None
        return ol is not None and nl >= ol
    return False


_VOLATILE_DEFAULT_RE = re.compile(
    r"\b(?:now|current_timestamp|clock_timestamp|random|gen_random_uuid"
    r"|uuid_generate_v4)\b(?:\s*\(\s*\))?",
    re.I,
)


# ---------------------------------------------------------------------------
# Migration schema state
# ---------------------------------------------------------------------------

def _normalize_schema(schema) -> dict:
    if schema is None:
        return {}
    if not isinstance(schema, dict):
        raise DdlAuditError("existing_schema must be a dict")
    out = {}
    for table, meta in schema.items():
        if not isinstance(table, str) or not isinstance(meta, dict):
            raise DdlAuditError("existing_schema entries must be objects")
        columns = meta.get("columns")
        if not isinstance(columns, dict):
            raise DdlAuditError("existing_schema table entries require a columns object")
        norm_cols = {}
        for col, cmeta in columns.items():
            if (
                not isinstance(col, str)
                or not isinstance(cmeta, dict)
                or not isinstance(cmeta.get("type"), str)
                or not isinstance(cmeta.get("nullable"), bool)
            ):
                raise DdlAuditError("invalid column metadata in existing_schema")
            norm_cols[col.lower()] = {"type": cmeta["type"], "nullable": cmeta["nullable"]}
        checks = meta.get("validated_not_null_checks", [])
        indexes = meta.get("indexes", [])
        if not isinstance(checks, list) or not isinstance(indexes, list):
            raise DdlAuditError("invalid metadata lists in existing_schema")
        out[table.lower()] = {
            "columns": norm_cols,
            "validated_not_null_checks": [str(c).lower() for c in checks],
            "indexes": [str(i).lower() for i in indexes],
        }
    return out


class _MigrationState:
    """Tracks schema knowledge while walking a migration script."""

    def __init__(self, existing_schema):
        self.existing = _normalize_schema(existing_schema)
        self.created: set[str] = set()  # tables created by this migration
        self.index_owner: dict[str, str] = {}
        for table, meta in self.existing.items():
            for idx in meta["indexes"]:
                self.index_owner[idx] = table

    def is_new(self, table: str) -> bool:
        """True for tables created (empty) by this migration."""
        return table in self.created

    def column_type(self, table: str, col: str):
        meta = self.existing.get(table)
        if meta and col in meta["columns"]:
            return meta["columns"][col]["type"]
        return None

    def has_validated_not_null_check(self, table: str, col: str) -> bool:
        meta = self.existing.get(table)
        return bool(meta and col in meta["validated_not_null_checks"])

    def rename_table(self, old: str, new: str) -> None:
        if old in self.created:
            self.created.discard(old)
            self.created.add(new)
        if old in self.existing:
            self.existing[new] = self.existing.pop(old)
        for idx, owner in list(self.index_owner.items()):
            if owner == old:
                self.index_owner[idx] = new

    def rename_column(self, table: str, old: str, new: str) -> None:
        meta = self.existing.get(table)
        if meta and old in meta["columns"]:
            meta["columns"][new] = meta["columns"].pop(old)
        if meta and old in meta["validated_not_null_checks"]:
            meta["validated_not_null_checks"] = [
                new if c == old else c for c in meta["validated_not_null_checks"]
            ]

    def drop_table(self, table: str) -> None:
        self.created.discard(table)
        self.existing.pop(table, None)
        for idx, owner in list(self.index_owner.items()):
            if owner == table:
                del self.index_owner[idx]


# ---------------------------------------------------------------------------
# Statement patterns
# ---------------------------------------------------------------------------

_BEGIN_RE = re.compile(r"^BEGIN(?:\s+(?:TRANSACTION|WORK))?\s*$", re.I)
_COMMIT_RE = re.compile(r"^COMMIT(?:\s+(?:TRANSACTION|WORK))?\s*$", re.I)
_CREATE_TABLE_RE = re.compile(
    r"^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>" + _QUALIFIED + r")\s*\(",
    re.I | re.S,
)
_DROP_TABLE_RE = re.compile(
    r"^DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<name>" + _QUALIFIED + r")"
    r"\s*(?:CASCADE|RESTRICT)?\s*$",
    re.I,
)
_CREATE_INDEX_RE = re.compile(
    r"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?P<conc>CONCURRENTLY\s+)?"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(?:(?P<idx>" + _IDENT + r")\s+)?ON\s+"
    r"(?:ONLY\s+)?(?P<name>" + _QUALIFIED + r")\s*\(",
    re.I | re.S,
)
_DROP_INDEX_RE = re.compile(
    r"^DROP\s+INDEX\s+(?P<conc>CONCURRENTLY\s+)?(?:IF\s+EXISTS\s+)?"
    r"(?P<idx>" + _IDENT + r")\s*(?:CASCADE|RESTRICT)?\s*$",
    re.I,
)
_ALTER_TABLE_RE = re.compile(
    r"^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<name>" + _QUALIFIED + r")"
    r"\s+(?P<actions>.*)$",
    re.I | re.S,
)

_ADD_COLUMN_RE = re.compile(
    r"^ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<col>" + _IDENT + r")\s+(?P<def>.*)$",
    re.I | re.S,
)
_DROP_COLUMN_RE = re.compile(
    r"^DROP\s+COLUMN\s+(?:IF\s+EXISTS\s+)?(?P<col>" + _IDENT + r")"
    r"\s*(?:CASCADE|RESTRICT)?\s*$",
    re.I,
)
_ALTER_TYPE_RE = re.compile(
    r"^ALTER\s+COLUMN\s+(?P<col>" + _IDENT + r")\s+(?:SET\s+DATA\s+)?TYPE\s+(?P<type>.*)$",
    re.I | re.S,
)
_SET_NOT_NULL_RE = re.compile(
    r"^ALTER\s+COLUMN\s+(?P<col>" + _IDENT + r")\s+SET\s+NOT\s+NULL\s*$", re.I
)
_ADD_FK_RE = re.compile(
    r"^ADD\s+CONSTRAINT\s+(?P<con>" + _IDENT + r")\s+FOREIGN\s+KEY\s*\([^)]*\)"
    r"\s*REFERENCES\s+(?P<parent>" + _QUALIFIED + r")\s*(?:\([^)]*\))?(?P<tail>.*)$",
    re.I | re.S,
)
_ADD_CHECK_RE = re.compile(
    r"^ADD\s+CONSTRAINT\s+(?P<con>" + _IDENT + r")\s+CHECK\s*\(.*$",
    re.I | re.S,
)
_VALIDATE_RE = re.compile(
    r"^VALIDATE\s+CONSTRAINT\s+(?P<con>" + _IDENT + r")\s*$", re.I
)
_RENAME_TABLE_RE = re.compile(r"^RENAME\s+TO\s+(?P<new>" + _IDENT + r")\s*$", re.I)
_RENAME_COLUMN_RE = re.compile(
    r"^RENAME\s+(?:COLUMN\s+)?(?P<old>" + _IDENT + r")\s+TO\s+(?P<new>" + _IDENT + r")\s*$",
    re.I,
)
_USING_SPLIT_RE = re.compile(r"\bUSING\b", re.I)
_NOT_VALID_TAIL_RE = re.compile(r"\bNOT\s+VALID\b\s*$", re.I)


def _has_not_valid(action: str) -> bool:
    return bool(_NOT_VALID_TAIL_RE.search(_blank_literals(action)))


# ---------------------------------------------------------------------------
# ALTER TABLE actions
# ---------------------------------------------------------------------------

def _analyze_action(action: str, table: str, state: _MigrationState):
    """Return (locks, risks, table_rewrite) for one ALTER TABLE action."""
    is_new = state.is_new(table)
    locks: dict[str, str] = {}
    risks: set[str] = set()
    rewrite = False

    m = _ADD_COLUMN_RE.match(action)
    if m:
        _merge_lock(locks, table, _AE)
        if is_new:
            return locks, risks, rewrite
        type_text, constraints = _split_type_and_constraints(m.group("def"))
        if not type_text:
            raise DdlAuditError("missing column type in ADD COLUMN action")
        blanked = _blank_literals(constraints)
        default_m = re.search(r"\bDEFAULT\b", blanked, re.I)
        not_null = bool(re.search(r"\bNOT\s+NULL\b", blanked, re.I))
        if default_m:
            # Volatile defaults force a full table rewrite on existing tables.
            if _VOLATILE_DEFAULT_RE.search(blanked[default_m.end():]):
                risks.add("TABLE_REWRITE")
                rewrite = True
        elif not_null:
            risks.add("NOT_NULL_WITHOUT_DEFAULT")
        return locks, risks, rewrite

    m = _DROP_COLUMN_RE.match(action)
    if m:
        _merge_lock(locks, table, _AE)
        return locks, risks, rewrite

    m = _ALTER_TYPE_RE.match(action)
    if m:
        _merge_lock(locks, table, _AE)
        if is_new:
            return locks, risks, rewrite
        col = _norm_ident(m.group("col"))
        new_type = _USING_SPLIT_RE.split(m.group("type"))[0].strip()
        if not new_type:
            raise DdlAuditError("missing target type in ALTER COLUMN TYPE action")
        old_type = state.column_type(table, col)
        compatible = (
            old_type is not None
            and _binary_compatible(_norm_type(old_type), _norm_type(new_type))
        )
        if not compatible:
            risks.add("TABLE_REWRITE")
            rewrite = True
        return locks, risks, rewrite

    m = _SET_NOT_NULL_RE.match(action)
    if m:
        _merge_lock(locks, table, _AE)
        if not is_new:
            col = _norm_ident(m.group("col"))
            if not state.has_validated_not_null_check(table, col):
                risks.add("FULL_TABLE_SCAN_LOCK")
        return locks, risks, rewrite

    m = _ADD_FK_RE.match(action)
    if m:
        # A foreign key takes SHARE ROW EXCLUSIVE on *both* the child and
        # the parent table (dual-table lock => deadlock hazard surface).
        parent = _norm_name(m.group("parent"))
        _merge_lock(locks, table, _SRE)
        _merge_lock(locks, parent, _SRE)
        if not is_new and not _has_not_valid(m.group("tail")):
            risks.add("UNVALIDATED_FK_SCAN")
        return locks, risks, rewrite

    m = _ADD_CHECK_RE.match(action)
    if m:
        _merge_lock(locks, table, _AE)
        if not is_new and not _has_not_valid(action):
            risks.add("FULL_TABLE_SCAN_LOCK")
        return locks, risks, rewrite

    m = _VALIDATE_RE.match(action)
    if m:
        _merge_lock(locks, table, _SUE)
        return locks, risks, rewrite

    m = _RENAME_TABLE_RE.match(action)
    if m:
        _merge_lock(locks, table, _AE)
        if not is_new:
            risks.add("BREAKING_RENAME")
        state.rename_table(table, _norm_ident(m.group("new")))
        return locks, risks, rewrite

    m = _RENAME_COLUMN_RE.match(action)
    if m:
        _merge_lock(locks, table, _AE)
        if not is_new:
            risks.add("BREAKING_RENAME")
        state.rename_column(
            table, _norm_ident(m.group("old")), _norm_ident(m.group("new"))
        )
        return locks, risks, rewrite

    raise DdlAuditError("unsupported ALTER TABLE action: " + action.strip()[:60])


# ---------------------------------------------------------------------------
# Statement analysis
# ---------------------------------------------------------------------------

def _analyze_alter(stmt: str, state: _MigrationState):
    m = _ALTER_TABLE_RE.match(stmt)
    table = _norm_name(m.group("name"))
    locks: dict[str, str] = {}
    risks: set[str] = set()
    rewrite = False
    actions = [a.strip() for a in _split_top_level(m.group("actions"))]
    if not any(actions):
        raise DdlAuditError("ALTER TABLE without actions")
    for action in actions:
        if not action:
            continue
        a_locks, a_risks, a_rewrite = _analyze_action(action, table, state)
        for t, lvl in a_locks.items():
            _merge_lock(locks, t, lvl)
        risks |= a_risks
        rewrite = rewrite or a_rewrite
    return locks, risks, rewrite


def _analyze_statement(stmt: str, state: _MigrationState, in_tx: bool):
    """Return (kind, locks, table_rewrite, risks) for one statement."""
    m = _CREATE_TABLE_RE.match(stmt)
    if m:
        table = _norm_name(m.group("name"))
        state.created.add(table)
        return "CREATE_TABLE", {table: _AE}, False, set()

    m = _DROP_TABLE_RE.match(stmt)
    if m:
        table = _norm_name(m.group("name"))
        risks = set() if state.is_new(table) else {"BLOCKS_READS_AND_WRITES"}
        state.drop_table(table)
        return "DROP_TABLE", {table: _AE}, False, risks

    m = _CREATE_INDEX_RE.match(stmt)
    if m:
        table = _norm_name(m.group("name"))
        concurrent = bool(m.group("conc"))
        idx = m.group("idx")
        if idx:
            state.index_owner[_norm_ident(idx)] = table
        risks: set[str] = set()
        if concurrent:
            if in_tx:
                risks.add("CONCURRENT_IN_TX")
            lock = _SUE
        else:
            lock = _SHARE
            if not state.is_new(table):
                risks.add("BLOCKS_WRITES")
        return "CREATE_INDEX", {table: lock}, False, risks

    m = _DROP_INDEX_RE.match(stmt)
    if m:
        idx = _norm_ident(m.group("idx"))
        concurrent = bool(m.group("conc"))
        # Resolve the index to its owning table when known; otherwise the
        # index name itself is the lock key.
        owner = state.index_owner.get(idx)
        key = owner if owner else idx
        risks = set()
        if concurrent:
            if in_tx:
                risks.add("CONCURRENT_IN_TX")
            lock = _SUE
        else:
            lock = _AE
            if owner and not state.is_new(owner):
                risks.add("BLOCKS_READS_AND_WRITES")
        state.index_owner.pop(idx, None)
        return "DROP_INDEX", {key: lock}, False, risks

    if _ALTER_TABLE_RE.match(stmt):
        locks, risks, rewrite = _analyze_alter(stmt, state)
        return "ALTER_TABLE", locks, rewrite, risks

    head = stmt.split(None, 1)[0].upper() if stmt.split() else stmt
    raise DdlAuditError("unsupported statement: " + head)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def audit_migration(sql: str, existing_schema: dict | None = None) -> dict:
    stmts = split_statements(sql)
    state = _MigrationState(existing_schema)
    statements = []
    transactions = []
    all_risks: set[str] = set()
    in_tx = False
    tx_locks: dict[str, str] = {}
    tx_risks: set[str] = set()

    for idx, raw in enumerate(stmts, 1):
        if _BEGIN_RE.match(raw):
            if in_tx:
                raise DdlAuditError("nested BEGIN is not allowed")
            in_tx = True
            tx_locks = {}
            tx_risks = set()
            statements.append({
                "index": idx, "kind": "BEGIN", "in_transaction": False,
                "locks": {}, "table_rewrite": False, "risks": [],
            })
            continue
        if _COMMIT_RE.match(raw):
            if not in_tx:
                raise DdlAuditError("COMMIT outside of a transaction")
            in_tx = False
            statements.append({
                "index": idx, "kind": "COMMIT", "in_transaction": True,
                "locks": {}, "table_rewrite": False, "risks": [],
            })
            transactions.append({
                "tx_index": len(transactions) + 1,
                "held_locks": _sorted_locks(tx_locks),
                "risks": sorted(tx_risks),
            })
            continue

        kind, locks, rewrite, risks = _analyze_statement(raw, state, in_tx)
        all_risks |= risks
        if in_tx:
            for t, lvl in locks.items():
                _merge_lock(tx_locks, t, lvl)
            tx_risks |= risks
        statements.append({
            "index": idx,
            "kind": kind,
            "in_transaction": in_tx,
            "locks": _sorted_locks(locks),
            "table_rewrite": rewrite,
            "risks": sorted(risks),
        })

    if in_tx:
        raise DdlAuditError("uncommitted transaction at end of script")

    return {
        "op": "audit",
        "statements": statements,
        "transactions": transactions,
        "all_risks": sorted(all_risks),
        "safe_for_zero_downtime": len(all_risks) == 0,
    }


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise DdlAuditError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise DdlAuditError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "audit":
            raise DdlAuditError("unsupported op")
        results.append(audit_migration(item["sql"], item.get("existing_schema")))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
