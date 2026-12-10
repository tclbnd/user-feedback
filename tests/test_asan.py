#!/usr/bin/env python3
"""ASan + UBSan stress check for crdttext."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "crdttext_asan"
TMP = ROOT / ".tmp"


def main():
    lines = ["INIT 4"]
    lines.append("LOCAL_INS 0 0 header_")
    lines.append("SYNC_ALL FWD")
    for r in range(4):
        lines.append(f"LOCAL_INS {r} 0 R{r}_head_")
        lines.append(f"LOCAL_INS {r} 4 R{r}_mid_")
        lines.append(f"LOCAL_DEL {r} 2 3")
    lines.append("SYNC_ALL SHUFFLE 777")
    lines.append("SYNC_ALL REV")
    lines.append("CONVERGED")

    TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        p = Path(td) / "asan_case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"rc={r.returncode}\nerr={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[-1]["all_equal"] is True and outs[-1]["pending_total"] == 0, outs[-1]
    print("asan tests passed")


if __name__ == "__main__":
    main()
