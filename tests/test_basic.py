import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "lockmgr"


def run_case(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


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


if __name__ == "__main__":
    test_basic_hierarchy_and_release()
    print("test_basic OK")
