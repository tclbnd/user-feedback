import json, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tdigest_asan"

def run_ops(lines):
    tmp = ROOT / "tmp"
    tmp.mkdir(exist_ok=True)
    p = tmp / "ops_asan.txt"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
    return [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]

def test_asan_merge():
    lines = ["NEW a 100", "NEW b 100"] + [f"ADD a {i} 1.0" for i in range(100)] + [f"ADD b {i+100} 2.0" for i in range(100)]
    lines += ["MERGE a b", "QUANTILE a 0.5", "CDF a 100.0", "STATS a"]
    out = run_ops(lines)
    assert out[-1]["count"] == 200

def test_asan_long_stream_and_extremes():
    lines = ["NEW a 200", "NEW b 200"]
    for i in range(200000):
        x = 10.0 ** ((i % 1000) * 0.012 - 6.0)
        w = 1.0 + (i % 17) * 0.5
        lines.append(f"ADD a {x:.17g} {w:.17g}")
    for i in range(1, 5000):
        lines.append(f"ADD b {i * 1.0:.17g} {1e-100 * (i % 3 + 1):.17g}")
    lines += ["MERGE a b", "QUANTILE a 0.0", "QUANTILE a 0.9999", "CDF a 0.0",
              "CDF a 1e12", "STATS a"]
    out = run_ops(lines)
    assert out[-1]["centroids"] <= 204

if __name__ == "__main__":
    test_asan_merge()
    test_asan_long_stream_and_extremes()
    print("test_asan OK")
