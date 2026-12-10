import json, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "s3fifo"

def run_ops(text):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text(text, encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        return [json.loads(l) for l in r.stdout.strip().splitlines() if l.strip()]

def test_basic_put_get_evict():
    out = run_ops("""
INIT 300 64
PUT k1 100 v1
PUT k2 100 v2
GET k1
PUT k3 100 v3
PUT k4 100 v4
GET k1
STATS
""")
    gets = [x for x in out if x["op"] == "get"]
    assert gets[0]["hit"] is True and gets[0]["val"] == "v1"
    assert gets[1]["hit"] is True and gets[1]["val"] == "v1"
    st = out[-1]
    assert st["used_bytes"] <= 300 and st["pin_violations"] == 0

if __name__ == "__main__":
    test_basic_put_get_evict()
    print("test_basic OK")
