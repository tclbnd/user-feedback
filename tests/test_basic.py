import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "hpackmux"


def main():
    r = subprocess.run([str(BIN), "unknown_subcmd"], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    j = json.loads(r.stdout.strip().splitlines()[-1])
    assert j.get("ok") is False and j.get("error") == "INVALID", j
    print("test_basic OK")


if __name__ == "__main__":
    main()
