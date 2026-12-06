"""Replayable merge-record views and split audits.

The merge journal produced by :class:`entgraph.engine.CaseRunner` is the
single source of truth for entity equivalence.  This module replays that
journal step by step so that operations can audit the profiles and relations
*before* and *after* every withdrawal (``split``), and cross-check the
replayed equivalence closure against an optional manual ledger embedded in
the input document.
"""

from .engine import evaluate_case


def replay_timeline(doc):
    """Replay ``doc`` and return the journal plus one snapshot per op.

    Returned mapping:

    ``journal``
        Append-only merge records with their current ``status``
        (``active`` / ``withdrawn``), in acceptance order.
    ``initial_snapshot``
        Profile/relation snapshot before any op runs (identity closure).
    ``timeline``
        One entry per op: ``{index, op, code, active_merges, snapshot}``;
        each snapshot contains ``entities``, ``edges`` and ``stats``.
    ``report``
        The final :func:`evaluate_case` report.
    """
    runner = _runner(doc)
    initial_snapshot = runner.snapshot()
    report = runner.run()
    journal = [
        {
            "seq": seq,
            "op_index": record["op_index"],
            "merge_id": record["merge_id"],
            "pairs": record["pairs"],
            "status": "withdrawn" if record["merge_id"] in runner.withdrawn else "active",
        }
        for seq, record in enumerate(runner.journal, start=1)
    ]
    return {
        "name": report["name"],
        "journal": journal,
        "initial_snapshot": initial_snapshot,
        "timeline": runner.timeline,
        "op_errors": report["op_errors"],
        "report": report,
    }


def split_audits(doc):
    """Return before/after profile-and-relation snapshots for every split op.

    For a rejected split (unknown or already withdrawn merge id) ``code`` is
    set and the before/after snapshots are identical because no state
    changed.
    """
    replay = replay_timeline(doc)
    timeline = replay["timeline"]
    audits = []
    for step in timeline:
        op = step["op"]
        if not isinstance(op, dict) or op.get("op") != "split":
            continue
        index = step["index"]
        before = timeline[index - 1]["snapshot"] if index > 0 else replay["initial_snapshot"]
        audits.append({
            "index": index,
            "merge_id": op.get("merge_id"),
            "code": step["code"],
            "before": before,
            "after": step["snapshot"],
        })
    return audits


def ledger_checks(doc):
    """Compare the final replayed graph with an embedded ``manual_ledger``.

    Returns ``None`` when the document carries no ``manual_ledger`` block,
    otherwise ``{"ok": bool, "checks": [{"name", "ok", "expected", "actual"}]}``.
    """
    ledger = doc.get("manual_ledger") if isinstance(doc, dict) else None
    if not isinstance(ledger, dict):
        return None

    report = evaluate_case(doc)
    entities = {entity["entity_id"]: entity for entity in report["entities"]}
    edge_set = {(edge["src"], edge["rel"], edge["dst"]) for edge in report["edges"]}
    checks = []

    def add(name, ok, expected, actual):
        checks.append({"name": name, "ok": bool(ok), "expected": expected, "actual": actual})

    canonical = ledger.get("canonical_profile")
    profile = entities.get(canonical) if canonical else None
    add("canonical_profile_exists", profile is not None, canonical,
        profile["entity_id"] if profile else None)

    expected_accounts = sorted(ledger.get("verified_accounts", []))
    add("verified_accounts_merged",
        profile is not None and profile["members"] == expected_accounts,
        expected_accounts, profile["members"] if profile else None)

    contact = ledger.get("contact")
    if isinstance(contact, dict) and profile is not None:
        attr = profile["attributes"].get(contact.get("key"))
        add("contact_value", attr is not None and attr["value"] == contact.get("value"),
            contact.get("value"), attr["value"] if attr else None)
        if "source" in contact:
            add("contact_source", attr is not None and attr["source"] == contact["source"],
                contact["source"], attr["source"] if attr else None)

    organization = ledger.get("organization")
    if organization is not None:
        works_at = sorted(dst for src, rel, dst in edge_set
                          if src == canonical and rel == "works_at")
        add("organization_relation",
            (canonical, "works_at", organization) in edge_set,
            organization, works_at)

    withdrawn = ledger.get("withdrawn_merge_id")
    if withdrawn is not None:
        add("withdrawn_merge_inactive",
            withdrawn not in report["stats"]["active_merges"],
            "absent from active_merges", report["stats"]["active_merges"])

    stray = ledger.get("stray_account")
    if stray is not None:
        stray_entity = entities.get(stray)
        add("stray_account_separate",
            stray_entity is not None and stray_entity["members"] == [stray],
            [stray], stray_entity["members"] if stray_entity else None)
        stray_org = ledger.get("stray_organization")
        if stray_org is not None:
            add("stray_organization_relation",
                (stray, "works_at", stray_org) in edge_set,
                True, (stray, "works_at", stray_org) in edge_set)
            add("stray_org_not_leaked_to_customer",
                (canonical, "works_at", stray_org) not in edge_set,
                f"no {stray_org} works_at edge on {canonical}",
                sorted(dst for src, rel, dst in edge_set
                       if src == canonical and rel == "works_at"))

    return {"ok": all(check["ok"] for check in checks), "checks": checks}


def _runner(doc):
    # Imported lazily so the module surface stays small and import order is
    # trivial.
    from .engine import CaseRunner
    return CaseRunner(doc)


__all__ = ["replay_timeline", "split_audits", "ledger_checks"]
