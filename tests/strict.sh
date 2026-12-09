#!/bin/sh
cd "$(dirname "$0")/.."
export TMPDIR="$PWD/.tmp"
cc -std=c11 -O2 -Wall -Wextra -Wpedantic -Wshadow -Wconversion \
   -Wsign-conversion -Wcast-align -Wstrict-prototypes \
   -fsanitize=address,undefined -fno-omit-frame-pointer \
   -o .tmp/tlsrec_strict src/tlsrec.c 2> .tmp/strict.err
rc=$?
grep -v xcrun .tmp/strict.err || true
echo "strict build rc=$rc"
exit $rc
