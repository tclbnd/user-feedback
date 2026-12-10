import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "compactgc_asan"

def test_asan_basic():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("INIT 8192\nALLOC a 256 1 11\nALLOC b 256 1 22\nSET_FIELD a 0 b\nPIN b\nGC_FULL\nCHECK a\nSTATS\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        st = [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()][-1]
        assert st["dangling_refs"] == 0 and st["pinned_moves"] == 0

if __name__ == "__main__":
    test_asan_basic()
    print("test_asan OK")
