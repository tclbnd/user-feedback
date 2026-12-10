#!/bin/sh
# Local build wrapper: keep compiler temp files inside the workspace.
export TMPDIR=/private/tmp/zq-single-pilot-yiqslsp3/N274/tmp
mkdir -p "$TMPDIR"
cd /private/tmp/zq-single-pilot-yiqslsp3/N274/work
mode="${1:-opt}"
if [ "$mode" = "strict" ]; then
  exec c++ -std=c++17 -O3 -Wall -Wextra -Wpedantic -Wshadow \
      -Wconversion -fsyntax-only src/http2frame.cpp
fi
if [ "$mode" = "inttest" ]; then
  exec c++ -std=c++17 -O2 -Wall -Wextra \
      -o /private/tmp/zq-single-pilot-yiqslsp3/N274/tmp/inttest \
      /private/tmp/zq-single-pilot-yiqslsp3/N274/tmp/inttest.cpp
fi
if [ "$mode" = "asan" ]; then
  exec c++ -std=c++17 -O1 -g -fsanitize=address,undefined \
      -fno-omit-frame-pointer -Wall -Wextra \
      -o http2frame_asan src/http2frame.cpp
fi
exec c++ -std=c++17 -O3 -Wall -Wextra -Wpedantic \
    -o http2frame src/http2frame.cpp
