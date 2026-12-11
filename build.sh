#!/bin/sh
# Local helper that keeps compiler temporary files inside the workspace and
# runs the test suites with a workspace-local TMPDIR.
set -e
cd "$(dirname "$0")"
TMPDIR="$(pwd)/.tmp"
mkdir -p "$TMPDIR"
export TMPDIR
export TMP="$TMPDIR"
export TEMP="$TMPDIR"
if [ "$1" = "--test" ]; then
    shift
    exec python3 "$@"
fi
exec make "$@"
