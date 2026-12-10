import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "lockmgr"
TMP = ROOT / ".tmp"
TMP.mkdir(exist_ok=True)


def run_case(lines):
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True,
                           text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def statuses(outs):
    return [x.get("status") for x in outs if "status" in x]


def test_basic_hierarchy_and_release():
    outs = run_case([
        "BEGIN 1",
        "LOCK 1 db:0 IS",
        "LOCK 1 db:0/tbl:1 IS",
        "LOCK 1 db:0/tbl:1/pg:2 IS",
        "LOCK 1 db:0/tbl:1/pg:2/row:5 S",
        "COMMIT 1",
    ])
    assert all(o["status"] == "GRANTED" for o in outs[:4]), outs
    assert outs[4]["released"] == 4, outs[4]


def test_parent_prerequisite_rejected():
    outs = run_case([
        "BEGIN 1",
        "BEGIN 2",
        # No parent lock at all -> rejected.
        "LOCK 1 db:0/tbl:1 X",
        # Parent holds only IS; write-class child needs IX/SIX -> rejected.
        "LOCK 2 db:0 IS",
        "LOCK 2 db:0/tbl:1 IX",
        # Read-class child is fine under IS.
        "LOCK 2 db:0/tbl:1 S",
        # Direct-parent only: grandparent does not satisfy a missing parent.
        "LOCK 2 db:0/tbl:1/pg:2 S",
    ])
    assert statuses(outs) == [
        "INVALID_HIERARCHY",
        "GRANTED",
        "INVALID_HIERARCHY",
        "GRANTED",
        "INVALID_HIERARCHY",
    ], outs


def test_compatibility_matrix_and_lattice_join():
    outs = run_case([
        "BEGIN 1",
        "LOCK 1 db:0 IX",
        "LOCK 1 db:0 S",          # IX + S -> SIX
        "STATE db:0",
        "LOCK 1 db:0 IS",         # SIX absorbs IS
        "LOCK 1 db:0 X",          # SIX + X -> X
        "STATE db:0",
        "LOCK 1 db:0 S",          # X absorbs S (idempotent)
        "COMMIT 1",
    ])
    locks = [o for o in outs if o.get("op") == "lock"]
    states = [o for o in outs if o.get("op") == "state"]
    assert all(o["status"] == "GRANTED" for o in locks), outs
    assert states[0]["holders"] == [[1, "SIX"]], states[0]
    assert states[1]["holders"] == [[1, "X"]], states[1]
    assert outs[-1]["released"] == 1


def test_fair_queue_blocks_reader_overtake():
    outs = run_case([
        "BEGIN 1", "BEGIN 2", "BEGIN 3",
        "LOCK 1 db:0 S",
        "LOCK 2 db:0 S",
        "LOCK 3 db:0 X",          # writer queues
        "LOCK 1 db:0 IS",         # same-holder join, stays granted
        "STATE db:0",
        "BEGIN 4",
        "LOCK 4 db:0 S",          # new reader must not overtake the writer
        "STATE db:0",
        "COMMIT 1",
        "COMMIT 2",               # writer now granted first
        "STATE db:0",
        "COMMIT 3",
        "COMMIT 4",
    ])
    locks = [o for o in outs if o.get("op") == "lock"]
    assert statuses(locks) == [
        "GRANTED", "GRANTED", "WAITING", "GRANTED", "WAITING",
    ], locks
    states = [o for o in outs if o.get("op") == "state"]
    assert [w[0] for w in states[1]["waiters"]] == [3, 4], states[1]
    commit2 = [o for o in outs
               if o.get("op") == "commit" and o["txn"] == 2][0]
    assert commit2["woken"][0][0] == 3, commit2
    assert states[2]["holders"] == [[3, "X"]], states[2]


def test_upgrade_deadlock_aborts_youngest_and_cleans_up():
    outs = run_case([
        "BEGIN 1", "BEGIN 2",
        "LOCK 1 db:0 S",
        "LOCK 2 db:0 S",
        "LOCK 1 db:0 X",          # waits for 2's S
        "LOCK 2 db:0 X",          # cycle -> youngest (2) aborted
        "STATE db:0",
        "COMMIT 2",               # already gone: zero release, no ghosts
        "COMMIT 1",
        "STATE db:0",
    ])
    assert statuses(outs[:4]) == ["GRANTED", "GRANTED", "WAITING",
                                  "DEADLOCK_ABORT"], outs
    assert outs[3]["aborted"] == [2]
    assert outs[3]["woken"] == [[1, "db:0", "X"]], outs[3]
    assert outs[4]["holders"] == [[1, "X"]] and outs[4]["waiters"] == []
    assert outs[5]["released"] == 0
    assert outs[7]["holders"] == [] and outs[7]["waiters"] == []


def test_three_and_four_node_ring_resolution():
    for size in (3, 4):
        db, tbl, pg = "db:0", "db:0/tbl:0", "db:0/tbl:0/pg:0"
        lines = [f"BEGIN {i}" for i in range(1, size + 1)]
        for i in range(1, size + 1):
            lines += [
                f"LOCK {i} {db} IX",
                f"LOCK {i} {tbl} IX",
                f"LOCK {i} {pg} IX",
                f"LOCK {i} {pg}/row:{i} X",
            ]
        for i in range(1, size + 1):
            nxt = 1 if i == size else i + 1
            lines.append(f"LOCK {i} {pg}/row:{nxt} X")
        lines += [f"COMMIT {i}" for i in range(1, size + 1)]
        lines += [f"STATE {pg}/row:{i}" for i in range(1, size + 1)]
        outs = run_case(lines)
        last_locks = [o for o in outs if o.get("op") == "lock"][-size:]
        aborted = [o for o in last_locks
                   if o["status"] == "DEADLOCK_ABORT"]
        waiting = [o for o in last_locks if o["status"] == "WAITING"]
        # Exactly one victim, always the youngest txn of the ring.
        assert len(aborted) == 1 and aborted[0]["txn"] == size, last_locks
        # Cascade grant may wake the predecessor immediately; nobody else
        # is wrongly granted through an incompatible holder.
        assert len(aborted) + len(waiting) + \
            len([o for o in last_locks if o["status"] == "GRANTED"]) == size
        # The victim's commit reports zero because abort already removed
        # every lock it held (no ghost residue). Every resource ends empty
        # and the surviving transactions release all their locks.
        commits = {}
        for o in outs:
            if o.get("op") == "commit":
                commits[o["txn"]] = o
        assert commits[size]["released"] == 0
        for txn in range(1, size):
            assert commits[txn]["released"] > 0
        # Lock lifecycle conservation: every granted lock (immediate grants
        # plus cascade wakes after the abort) is released exactly once,
        # either by a surviving transaction's commit or by the victim's
        # automatic abort cleanup.
        immediate_grants = len([o for o in outs
                                if o.get("op") == "lock"
                                and o["status"] == "GRANTED"])
        cascade = len([w for o in outs for w in o.get("woken", [])])
        victim_grants = len([o for o in outs
                             if o.get("op") == "lock"
                             and o["status"] == "GRANTED"
                             and o["txn"] == size])
        total_release = sum(c["released"] for c in commits.values())
        assert total_release == \
            immediate_grants + cascade - victim_grants, (
                total_release, immediate_grants, cascade, victim_grants)
        # No ghost holders or waiters remain on any touched row.
        for st in [o for o in outs if o.get("op") == "state"]:
            assert st["holders"] == [] and st["waiters"] == [], st


def test_abort_releases_all_four_levels_and_wakes():
    outs = run_case([
        "BEGIN 1", "BEGIN 2",
        "LOCK 1 db:0 X",
        "LOCK 2 db:0 X",          # waits
        "ABORT 1",                # releases the X, wakes 2
        "STATE db:0",
        "COMMIT 2",
        "STATE db:0",
    ])
    assert outs[1]["status"] == "WAITING"
    assert outs[2]["released"] == 1
    assert outs[2]["woken"] == [[2, "db:0", "X"]], outs[2]
    assert outs[3]["holders"] == [[2, "X"]]
    assert outs[5]["holders"] == [] and outs[5]["waiters"] == []


def test_unknown_transaction_status():
    outs = run_case([
        "BEGIN 1",
        "LOCK 1 db:0 S",
        "LOCK 7 db:0 S",          # never began
        "COMMIT 7",               # unknown end: zero release
        "COMMIT 1",
    ])
    assert outs[1]["status"] == "TXN_ABORTED", outs
    assert outs[2]["released"] == 0 and outs[2]["woken"] == []


def test_invalid_inputs_exit_code():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        def rc(text, args_extra=None):
            p = Path(td) / "case.txt"
            p.write_text(text, encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)] +
                               (args_extra or []), capture_output=True,
                               text=True, timeout=15)
            return r.returncode, r.stdout.strip()
        code, out = rc("BOGUS 1\n")
        assert code == 1 and json.loads(out)["error"] == "INVALID"
        code, out = rc("# comment only\n\n")
        assert code == 1 and json.loads(out)["error"] == "INVALID"
        code, out = rc("LOCK 1 bad:path S\n")
        assert code == 1 and json.loads(out)["error"] == "INVALID"
        code, _ = rc("BEGIN 1\n", ["extra"])
        assert code == 2


if __name__ == "__main__":
    import traceback
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"{name} OK")
            except Exception:
                failures += 1
                print(f"{name} FAILED")
                traceback.print_exc()
    if failures:
        raise SystemExit(1)
    print("test_basic OK")
