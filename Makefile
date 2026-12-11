CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic -ffp-contract=off
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic -ffp-contract=off

.PHONY: all test asan clean

all: lpdual

lpdual: src/lpdual.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

lpdual_asan: src/lpdual.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: lpdual
	python3 tests/test_basic.py

asan: lpdual_asan
	python3 tests/test_asan.py

clean:
	rm -f lpdual lpdual_asan
	rm -rf lpdual_asan.dSYM
