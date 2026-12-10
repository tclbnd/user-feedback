CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra
# Keep compiler/linker temporary files inside the workspace-private tmp dir
# (sandboxed environments block writes to the default system temp path).
export TMPDIR := /private/tmp/zq-single-pilot-uxq_bj4n/N272/tmp

.PHONY: all test asan robust robust-asan clean

all: colscan

colscan: src/colscan.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

colscan_asan: src/colscan.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: colscan
	python3 -B tests/test_basic.py

asan: colscan_asan
	python3 -B tests/test_asan.py

robust: colscan
	python3 -B tests/test_robust.py

robust-asan: colscan_asan
	ASAN_BIN=1 python3 -B tests/test_robust.py

clean:
	rm -f colscan colscan_asan *.o
