import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_sc(lines, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "s.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(ROOT / "rangedel"), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def main():
    outs = run_sc([
        "PUT k1 v1",
        "PUT k2 v2",
        "PUT k3 v3",
        "DEL k2",
        "GET k1",
        "GET k2",
        "SCAN k1 k3",
        "REV_SCAN k1 k3",
    ])
    assert outs[0] == {"op": "get", "key": "k1", "found": True, "value": "v1"}
    assert outs[1] == {"op": "get", "key": "k2", "found": False, "value": ""}
    assert outs[2]["items"] == [["k1", "v1"], ["k3", "v3"]]
    assert outs[3]["items"] == [["k3", "v3"], ["k1", "v1"]]

    bad = subprocess.run([str(ROOT / "rangedel"), "badcmd"], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert bad.returncode == 1 and json.loads(bad.stdout.strip()) == {"ok": False, "error": "INVALID"}
    print("test_basic OK")


if __name__ == "__main__":
    main()
