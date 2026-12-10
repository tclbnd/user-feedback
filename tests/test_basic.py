import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "compactgc"

def run_ops(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        return [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]

def test_basic_alloc_and_full_gc():
    out = run_ops([
        "INIT 4096",
        "ALLOC r1 128 2 101",
        "ALLOC r2 128 2 202",
        "SET_FIELD r1 0 r2",
        "ROOT_DEL r2",
        "GC_FULL",
        "CHECK r1",
        "STATS",
    ])
    chk = [x for x in out if x["op"] == "check"][0]
    st = out[-1]
    assert chk["alive"] is True and chk["tag"] == 101 and chk["child_tags"] == [202, -1], chk
    assert st["live_objects"] == 2 and st["dangling_refs"] == 0 and st["corrupted_payloads"] == 0, st

if __name__ == "__main__":
    test_basic_alloc_and_full_gc()
    print("test_basic OK")
