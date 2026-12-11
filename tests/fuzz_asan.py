#!/usr/bin/env python3
"""Run both fuzz scenario generators against the ASan/UBSan binary."""
import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASAN = ROOT / "raftsim_asan"
TMP = Path("/private/tmp/zq-single-pilot-lycdnvgf/N271/tmp")


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tests" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_asan(lines, casefile):
    p = TMP / casefile
    p.write_text("\n".join(lines) + "\n", encoding="ascii")
    r = subprocess.run([str(ASAN), "run", str(p)], capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stdout
    assert "Sanitizer" not in r.stderr, r.stderr
    assert "runtime error" not in r.stderr, r.stderr


def main():
    gen = load("fuzz_check")
    for seed in range(40):
        lines, _ = gen.scenario(seed)
        run_asan(lines, "asan_fuzz_case.txt")
    snap = load("fuzz_snapshot")
    for seed in range(40):
        run_asan(snap.scenario(seed), "asan_fuzz_snap.txt")
    print("fuzz_asan: OK (80 scenarios under ASan/UBSan)")


if __name__ == "__main__":
    main()
