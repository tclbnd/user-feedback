"""PostgreSQL DDL migration lock and rewrite auditor."""
from __future__ import annotations

import re


class DdlAuditError(ValueError):
    """Raised when SQL syntax, transaction nesting, or schema is invalid."""


def split_statements(sql: str) -> list[str]:
    return [s.strip() for s in sql.split(";") if s.strip()]


def audit_migration(sql: str, existing_schema: dict | None = None) -> dict:
    stmts = split_statements(sql)
    out = []
    all_risks = set()
    for idx, raw in enumerate(stmts, 1):
        up = raw.upper()
        locks = {}
        risks = []
        rewrite = False
        kind = "OTHER"
        if up.startswith("BEGIN"):
            kind = "BEGIN"
        elif up.startswith("COMMIT"):
            kind = "COMMIT"
        elif up.startswith("CREATE TABLE"):
            kind = "CREATE_TABLE"
            m = re.search(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", raw, re.I)
            if m:
                locks[m.group(1).lower()] = "ACCESS EXCLUSIVE"
        elif up.startswith("CREATE"):
            kind = "CREATE_INDEX"
            m = re.search(r"ON\s+(\w+)", raw, re.I)
            if m:
                locks[m.group(1).lower()] = "SHARE UPDATE EXCLUSIVE" if "CONCURRENTLY" in up else "SHARE"
                if "CONCURRENTLY" not in up:
                    risks.append("BLOCKS_WRITES")
        elif up.startswith("ALTER TABLE"):
            kind = "ALTER_TABLE"
            m = re.search(r"ALTER\s+TABLE\s+(\w+)", raw, re.I)
            if m:
                locks[m.group(1).lower()] = "ACCESS EXCLUSIVE"
            if "TYPE" in up:
                rewrite = True
                risks.append("TABLE_REWRITE")
        all_risks.update(risks)
        out.append({"index": idx, "kind": kind, "in_transaction": False, "locks": locks, "table_rewrite": rewrite, "risks": sorted(set(risks))})
    return {
        "op": "audit",
        "statements": out,
        "transactions": [],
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
