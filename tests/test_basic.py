import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tdigest"

def run_ops(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        return [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]

def test_basic_uniform():
    lines = ["NEW d 100"] + [f"ADD d {i}" for i in range(1, 201)] + ["QUANTILE d 0.5", "QUANTILE d 0.0", "QUANTILE d 1.0", "STATS d"]
    out = run_ops(lines)
    assert abs(out[0]["value"] - 100.5) <= 2.5, out[0]
    assert abs(out[1]["value"] - 1.0) <= 1e-9, out[1]
    assert abs(out[2]["value"] - 200.0) <= 1e-9, out[2]

if __name__ == "__main__":
    test_basic_uniform()
    print("test_basic OK")
