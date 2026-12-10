CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: domtree

domtree: src/domtree.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

domtree_asan: src/domtree.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: domtree
	python3 -B tests/test_basic.py

asan: domtree_asan
	python3 -B tests/test_asan.py

bench: domtree
	./domtree bench

clean:
	rm -f domtree domtree_asan
	rm -rf domtree_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
