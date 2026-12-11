import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.cnf"
        p.write_text("p cnf 4 5\n1 2 0\n-1 3 0\n-2 4 0\n-3 -4 0\n2 3 0\n", encoding="utf-8")
        r = subprocess.run([str(ROOT / "cdclsat_asan"), "solve", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        j = json.loads(r.stdout.strip())
        assert j["ok"] is True and j["status"] == "SAT" and j["verified"] is True
    print("test_asan OK")


if __name__ == "__main__":
    main()
