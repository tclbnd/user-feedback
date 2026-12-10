#!/usr/bin/env python3
"""ASan/UBSan smoke tests for diffpatch."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "diffpatch_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a = td / "a.txt"
        b = td / "b.txt"
        c = td / "c.txt"
        p = td / "p.diff"
        o = td / "o.txt"
        m = td / "m.txt"
        a.write_text("\n".join(f"r{i}" for i in range(400)) + "\n", encoding="ascii")
        b_lines = [f"r{i}" for i in range(400)]
        b_lines[50] = "mod_b"
        del b_lines[120]
        b_lines.insert(250, "ins_b")
        b.write_text("\n".join(b_lines) + "\n", encoding="ascii")
        c_lines = [f"r{i}" for i in range(400)]
        c_lines[50] = "mod_c"
        c_lines[300] = "clean_c"
        c.write_text("\n".join(c_lines) + "\n", encoding="ascii")

        for args in (["diff", str(a), str(b), str(p)], ["apply", str(a), str(p), str(o)], ["merge3", str(a), str(b), str(c), str(m)]):
            r = subprocess.run([str(BIN)] + args, capture_output=True, text=True, timeout=30)
            assert r.returncode == 0 and "Sanitizer" not in r.stderr, (args, r.returncode, r.stderr)
        assert o.read_text(encoding="ascii") == b.read_text(encoding="ascii")
    print("test_asan: OK")


if __name__ == "__main__":
    main()
