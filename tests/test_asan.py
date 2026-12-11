import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    r = subprocess.run([str(ROOT / "rv32trace_asan"), "unknown"], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert r.returncode == 1 and json.loads(r.stdout.strip()) == {"ok": False, "error": "INVALID"}
    print("test_asan OK")


if __name__ == "__main__":
    main()
