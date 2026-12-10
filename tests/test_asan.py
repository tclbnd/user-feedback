import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "linkcut_asan"

def test_asan_basic():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("INIT 5\nLINK 1 2\nLINK 2 3\nPATH_ADD 1 3 5\nPATH_SUM 1 3\nCUT 1 2\nCONNECTED 1 3\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        out = [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]
        assert out[-1]["connected"] is False

if __name__ == "__main__":
    test_asan_basic()
    print("test_asan OK")
