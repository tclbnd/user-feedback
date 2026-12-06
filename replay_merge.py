#!/usr/bin/env python3
"""Replay an entgraph merge record and audit every withdrawal (split).

This is the diagnostic companion to ``entgraph_check.py``.  It replays the
append-only merge journal of an input document, prints the equivalence
closure after every operation, and shows profile/relation snapshots before
and after each ``split``.  When the document carries a ``manual_ledger``
block (as ``fixtures/customer_channels.json`` does), the final replay is
cross-checked against that ledger and the process exits with status 2 if any
check fails.

Usage:
    python3 -B replay_merge.py <input.json> [input.json ...] [--json]
"""
import json
import sys
from pathlib import Path

from entgraph.replay import ledger_checks, replay_timeline, split_audits

try:  # macOS / minimal locales may default to ASCII; the report is Chinese.
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except (AttributeError, ValueError):
    pass


def render_entities(snapshot):
    lines = []
    for entity in snapshot["entities"]:
        lines.append(
            f"    档案 {entity['entity_id']} [{entity['type']}] "
            f"members={entity['members']}"
        )
        for key, attr in entity["attributes"].items():
            lines.append(
                f"      属性 {key}={attr['value']!r} "
                f"(source={attr['source']}, updated_at={attr['updated_at']})"
            )
    return "\n".join(lines) if lines else "    （无实体）"


def render_edges(snapshot):
    if not snapshot["edges"]:
        return "    （无有效关系）"
    return "\n".join(
        f"    关系 {edge['src']} --{edge['rel']}--> {edge['dst']}"
        for edge in snapshot["edges"]
    )


def render_stats(snapshot):
    stats = snapshot["stats"]
    return (
        f"    stats: active_merges={stats['active_merges']} "
        f"self_loops_dropped={stats['self_loops_dropped']} "
        f"duplicate_edges_dropped={stats['duplicate_edges_dropped']}"
    )


def print_human(doc, path):
    replay = replay_timeline(doc)
    print(f"=== 归并记录回放: {path.name} ({replay['name']}) ===")
    print("等价语义: owl:sameAs 为等价关系（自反/对称/传递）；"
          "规范 ID = 类内最小 ID；split = 撤回一条归并记录后重放其余记录。")

    print("\n[1] 可重放归并日志（append-only journal，回放的唯一事实来源）")
    if not replay["journal"]:
        print("    （没有已接受的 same_as 记录）")
    for record in replay["journal"]:
        pairs = "; ".join(f"{left} ~ {right}" for left, right in record["pairs"])
        print(f"    #{record['seq']:>2} op[{record['op_index']:>2}] "
              f"merge_id={record['merge_id']:<18} status={record['status']:<9} {pairs}")
    if replay["op_errors"]:
        print("    操作拒绝 op_errors:")
        for error in replay["op_errors"]:
            print(f"      op[{error['index']}] {error['code']}")

    print("\n[2] 逐步回放（每步后的档案与关系快照）")
    queries_by_index = {q["index"]: q for q in replay["report"]["queries"]}
    for step in replay["timeline"]:
        op = step["op"] if isinstance(step["op"], dict) else {}
        kind = op.get("op", "?")
        detail = ""
        if kind == "same_as":
            detail = f" merge_id={op.get('merge_id')} pairs={op.get('pairs')}"
        elif kind == "split":
            detail = f" merge_id={op.get('merge_id')}"
        elif kind == "query":
            detail = (f" from={op.get('from')} k={op.get('k', 2)} "
                      f"rels={op.get('rels')}")
        verdict = f"  => REJECTED {step['code']}" if step["code"] else "  => applied"
        print(f"\n  -- op[{step['index']}] {kind}{detail}{verdict}")
        print(f"     active_merges={step['active_merges']}")
        print(render_entities(step["snapshot"]))
        print(render_edges(step["snapshot"]))
        print(render_stats(step["snapshot"]))
        if kind == "query" and step["index"] in queries_by_index:
            query = queries_by_index[step["index"]]
            nodes = [(node["entity_id"], node["depth"]) for node in query["nodes"]]
            print(f"     query: start={query['start']} k={query['k']} nodes={nodes}")

    print("\n[3] 每次撤回（split）前后核对")
    audits = split_audits(doc)
    if not audits:
        print("    （文档中没有 split 操作）")
    for audit in audits:
        print(f"\n  * split op[{audit['index']}] merge_id={audit['merge_id']} "
              f"result={audit['code'] or 'applied'}")
        print("    --- 撤回前档案 ---")
        print(render_entities(audit["before"]))
        print("    --- 撤回前关系 ---")
        print(render_edges(audit["before"]))
        print("    --- 撤回后档案（重放剩余活跃归并记录） ---")
        print(render_entities(audit["after"]))
        print("    --- 撤回后关系 ---")
        print(render_edges(audit["after"]))
        print(render_stats(audit["after"]))

    checks = ledger_checks(doc)
    if checks:
        print("\n[4] 回放结果与人工台账（manual_ledger）对照")
        for check in checks["checks"]:
            mark = "PASS" if check["ok"] else "FAIL"
            print(f"    [{mark}] {check['name']}: "
                  f"expected={check['expected']!r} actual={check['actual']!r}")
        print(f"    ledger_match={checks['ok']}")
        return 0 if checks["ok"] else 2
    return 0


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    paths = [arg for arg in args if not arg.startswith("--")]
    if not paths:
        print("usage: python3 -B replay_merge.py <input.json> [input.json ...] [--json]",
              file=sys.stderr)
        return 2

    exit_code = 0
    for raw_path in paths:
        path = Path(raw_path)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"{path}: cannot read JSON document: {exc}", file=sys.stderr)
            exit_code = 1
            continue
        if as_json:
            print(json.dumps(replay_timeline(doc), ensure_ascii=False, indent=2))
            continue
        try:
            status = print_human(doc, path)
        except Exception as exc:  # diagnostic tool should report, not traceback blindly
            print(f"{path}: replay failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            exit_code = 1
            continue
        if status != 0:
            exit_code = status
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
