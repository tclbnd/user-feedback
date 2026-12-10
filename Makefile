CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: domtree

domtree.o: src/domtree.cpp
	$(CXX) $(CXXFLAGS) -c $< -o $@

domtree: domtree.o
	$(CXX) $(CXXFLAGS) $< -o $@

domtree_asan.o: src/domtree.cpp
	$(CXX) $(ASANFLAGS) -c $< -o $@

domtree_asan: domtree_asan.o
	$(CXX) $(ASANFLAGS) $< -o $@

test: domtree
	python3 -B tests/test_basic.py
	python3 -B tests/test_correctness.py

asan: domtree_asan
	python3 -B tests/test_asan.py
	python3 -B tests/test_correctness.py --asan

bench: domtree
	./domtree bench

clean:
	rm -f domtree domtree_asan domtree.o domtree_asan.o
	rm -rf domtree_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
