import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tdigest_asan"

def test_asan_merge():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        lines = ["NEW a 100", "NEW b 100"] + [f"ADD a {i} 1.0" for i in range(100)] + [f"ADD b {i+100} 2.0" for i in range(100)]
        lines += ["MERGE a b", "QUANTILE a 0.5", "CDF a 100.0", "STATS a"]
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        out = [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]
        assert out[-1]["count"] == 200

if __name__ == "__main__":
    test_asan_merge()
    print("test_asan OK")
