import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        p.write_text("PUT a 1\nPUT b 2\nDEL a\nGET b\nSCAN a z\n", encoding="utf-8")
        r = subprocess.run([str(ROOT / "rangedel_asan"), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[0]["found"] is True and outs[1]["items"] == [["b", "2"]]
    print("test_asan OK")


if __name__ == "__main__":
    main()
