import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "linkcut"

def run_ops(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        return [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]

def test_basic_chain():
    out = run_ops([
        "INIT 4",
        "SET_VAL 1 10",
        "SET_VAL 2 20",
        "SET_VAL 3 30",
        "LINK 1 2",
        "LINK 2 3",
        "PATH_SUM 1 3",
        "PATH_MAX 1 3",
        "CONNECTED 1 4",
    ])
    ps = [x for x in out if x["op"] == "path_sum"][0]
    pm = [x for x in out if x["op"] == "path_max"][0]
    cn = [x for x in out if x["op"] == "connected"][0]
    assert ps["ok"] and ps["value"] == 60 and ps["len"] == 3, ps
    assert pm["ok"] and pm["value"] == 30, pm
    assert cn["connected"] is False, cn

if __name__ == "__main__":
    test_basic_chain()
    print("test_basic OK")
