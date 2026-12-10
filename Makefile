CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: bwtblock

bwtblock: src/bwtblock.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

bwtblock_asan: src/bwtblock.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: bwtblock
	python3 tests/test_basic.py

asan: bwtblock_asan
	python3 tests/test_asan.py

clean:
	rm -f bwtblock bwtblock_asan
	rm -rf bwtblock_asan.dSYM
