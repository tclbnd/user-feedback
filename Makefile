CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -pthread -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -pthread -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: lockmgr

lockmgr: src/lockmgr.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

lockmgr_asan: src/lockmgr.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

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
