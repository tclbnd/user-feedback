import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "s3fifo_asan"

def test_asan_basic():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("INIT 400 64\nPUT a 100 va\nPIN a\nPUT b 150 vb\nPUT c 150 vc\nUNPIN a\nDEL b\nSTATS\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        lines = [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]
        assert lines[-1]["pin_violations"] == 0

if __name__ == "__main__":
    test_asan_basic()
    print("test_asan OK")
