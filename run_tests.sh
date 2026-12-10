#!/bin/sh
# Test wrapper: keep Python tempfiles inside the writable workspace so the
# sandboxed environment can create/remove TemporaryDirectory contents.
export TMPDIR=/private/tmp/zq-single-pilot-yiqslsp3/N274/tmp
mkdir -p "$TMPDIR"
cd /private/tmp/zq-single-pilot-yiqslsp3/N274/work
mode="${1:-basic}"
if [ "$mode" = "fuzz_asan" ]; then
  export HTTP2FRAME_BIN=/private/tmp/zq-single-pilot-yiqslsp3/N274/work/http2frame_asan
  exec python3 -B tests/test_fuzz.py
fi
if [ "$mode" = "asan" ]; then
  exec python3 -B tests/test_asan.py
fi
if [ "$mode" = "fuzz" ]; then
  exec python3 -B tests/test_fuzz.py
fi
exec python3 -B tests/test_basic.py
