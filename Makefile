CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: piecetable

piecetable: src/piecetable.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

piecetable_asan: src/piecetable.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: piecetable
	python3 -B tests/test_basic.py

asan: piecetable_asan
	python3 -B tests/test_asan.py

bench: piecetable
	./piecetable bench

clean:
	rm -f piecetable piecetable_asan
	rm -rf piecetable_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
