import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ebrhash"


def test_basic_put_get_del():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join([
            "INIT 16",
            "PUT 10 100",
            "PUT 20 200",
            "GET 10",
            "PUT 10 150",
            "GET 10",
            "DEL 20",
            "GET 20",
            "SNAPSHOT",
        ]) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        rows = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert rows[0]["found"] and rows[0]["val"] == 100
        assert rows[1]["found"] and rows[1]["val"] == 150
        assert not rows[2]["found"]
        assert rows[3]["count"] == 1 and rows[3]["duplicates"] == 0


if __name__ == "__main__":
    test_basic_put_get_del()
    print("test_basic OK")
