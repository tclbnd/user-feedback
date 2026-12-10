CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -pthread -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -pthread -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

# Keep all compiler temporary artifacts inside the workspace so the build
# works in sandboxed environments without a writable system temp directory.
export TMPDIR := $(abspath .tmp)

all: lockmgr

lockmgr: src/lockmgr.cpp .tmp
	$(CXX) $(CXXFLAGS) -o $@ $<

lockmgr_asan: src/lockmgr.cpp .tmp
	$(CXX) $(ASANFLAGS) -o $@ $<

.tmp:
	mkdir -p .tmp

test: lockmgr
	python3 -B tests/test_basic.py

asan: lockmgr_asan
	python3 -B tests/test_asan.py

bench: lockmgr
	./lockmgr bench

clean:
	rm -f lockmgr lockmgr_asan
	rm -rf lockmgr_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
