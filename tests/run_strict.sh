#!/bin/sh
cd "$(dirname "$0")/.."
export ASAN_OPTIONS=detect_leaks=0
export TLSREC_BIN="$PWD/.tmp/tlsrec_strict"
python3 -B tests/gen_check.py 2>&1 | grep -v xcrun | tail -3
python3 -B tests/fuzz_check.py 2>/dev/null
python3 -B tests/diff_check.py 2>/dev/null
