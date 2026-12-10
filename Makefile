CXX ?= c++
# Sandboxed shells may ship a non-writable TMPDIR; keep compiler/linker temp
# files inside the workspace so `make` works without an exported environment.
TMPDIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))tmp)
export TMPDIR
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: percolator

percolator: src/percolator.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) -o $@ $<

percolator_asan: src/percolator.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASANFLAGS) -o $@ $<

test: percolator
	python3 -B tests/test_basic.py

asan: percolator_asan
	python3 -B tests/test_asan.py

clean:
	rm -f percolator percolator_asan
	rm -rf percolator.dSYM percolator_asan.dSYM

.PHONY: all test asan clean
