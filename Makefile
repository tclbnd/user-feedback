CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: tensorgrad

tensorgrad: src/tensorgrad.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

tensorgrad_asan: src/tensorgrad.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: tensorgrad
	python3 tests/test_basic.py

asan: tensorgrad_asan
	python3 tests/test_asan.py

clean:
	rm -f tensorgrad tensorgrad_asan
	rm -rf tensorgrad_asan.dSYM
