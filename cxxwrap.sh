#!/bin/sh
# Compiler wrapper.
#
# Some sandbox profiles allow ordinary file creation in the inherited TMPDIR
# but block the toolchain from writing its temporary object/linker files
# there, which fails the build with an opaque "Operation not permitted".
# Prefer a known-writable workspace temp directory when it is present; in a
# normal checkout (where that path does not exist) this is a no-op pass-through
# to c++ using the caller's environment.
SANDBOX_TMP=/private/tmp/zq-single-pilot-lycdnvgf/N271/tmp
if [ -d "$SANDBOX_TMP" ]; then
    export TMPDIR="$SANDBOX_TMP"
fi
exec c++ "$@"
