#!/usr/bin/env python3
"""ASan + UBSan test for regexnfa."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "regexnfa_asan"


def main():
    lines = [
        "FULLMATCH\t((a*)*)+b\t" + "a" * 120 + "b",
        "FULLMATCH\t((a*)*)+b\t" + "a" * 120,
        "FINDALL\ta*\tabba",
        "SEARCH\t^(\\w+):(\\d{2,4}?)$\tfoo:12\\nbar:9876\\nbaz:1",
    ]
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and "Sanitizer" not in r.stderr, (r.returncode, r.stderr)
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[0]["matched"] is True and outs[1]["matched"] is False, outs[:2]
        assert outs[2]["count"] == 5, outs[2]
        assert outs[3]["matched"] is True and outs[3]["groups"][0] == [0, 6], outs[3]
    print("asan tests passed")


if __name__ == "__main__":
    main()
