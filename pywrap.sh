#!/bin/sh
# Python test wrapper.
#
# Prefer a known-writable workspace temp directory when present so the test
# harness's tempfile.TemporaryDirectory() works inside restricted sandboxes;
# in a normal checkout (path absent) this is a no-op pass-through to python3.
SANDBOX_TMP=/private/tmp/zq-single-pilot-lycdnvgf/N271/tmp
if [ -d "$SANDBOX_TMP" ]; then
    export TMPDIR="$SANDBOX_TMP"
fi
exec python3 -B "$@"
