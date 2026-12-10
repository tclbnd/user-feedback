import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "lockmgr_asan"
TMP = ROOT / ".tmp"
TMP.mkdir(exist_ok=True)


def main():
    lines = [
        "BEGIN 1",
        "BEGIN 2",
        "LOCK 1 db:0 IX",
        "LOCK 2 db:0 IS",
        "LOCK 1 db:0/tbl:0 X",
        "LOCK 2 db:0/tbl:0 S",
        "COMMIT 1",
        "COMMIT 2",
        # Hierarchy rejection, upgrade deadlock and full cleanup.
        "BEGIN 3",
        "BEGIN 4",
        "LOCK 3 db:1 S",
        "LOCK 4 db:1 S",
        "LOCK 3 db:1 X",
        "LOCK 4 db:1 X",
        "STATE db:1",
        "COMMIT 3",
        "COMMIT 4",
    ]
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        p = Path(td) / "asan.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True,
                           text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and \
            "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        rows = [json.loads(x) for x in r.stdout.strip().splitlines()
                if x.strip()]
        assert len(rows) == 13
        statuses = [o["status"] for o in rows if o.get("op") == "lock"]
        assert statuses == [
            "GRANTED", "GRANTED", "GRANTED", "WAITING",
            "GRANTED", "GRANTED", "WAITING", "DEADLOCK_ABORT",
        ], statuses
        state = [o for o in rows if o.get("op") == "state"][0]
        assert state["holders"] == [[3, "X"]] and state["waiters"] == []
    # Stress the threaded path under the sanitizers as well.
    rb = subprocess.run([str(BIN), "bench"], capture_output=True, text=True,
                        timeout=60)
    assert rb.returncode == 0, rb.stdout + rb.stderr
    bench = json.loads(rb.stdout.strip())
    assert bench["ok"] is True and bench["compat_violations"] == 0
    assert bench["leaked_locks"] == 0 and bench["deadlocks_resolved"] > 0
    assert "AddressSanitizer" not in rb.stderr and \
        "UndefinedBehaviorSanitizer" not in rb.stderr, rb.stderr
    print("test_asan OK")


if __name__ == "__main__":
    main()
