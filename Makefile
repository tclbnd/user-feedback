CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan bench clean

all: bddsat

bddsat: src/bddsat.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

bddsat_asan: src/bddsat.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: bddsat
	python3 tests/test_basic.py
	python3 tests/satcount_scope.py
	python3 tests/errors.py
	python3 tests/fuzz_check.py

bench: bddsat
	./bddsat bench

asan: bddsat_asan
	python3 tests/test_asan.py
	python3 tests/errors.py
	python3 tests/satcount_scope.py

clean:
	rm -f bddsat bddsat_asan
	rm -rf bddsat_asan.dSYM
	rm -rf build
