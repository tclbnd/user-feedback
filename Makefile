CXX ?= g++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all bench asan clean test

all: wasmchk

wasmchk: src/wasmchk.cpp
	$(CXX) $(CXXFLAGS) -o wasmchk src/wasmchk.cpp

bench: wasmchk
	./wasmchk bench

asan: src/wasmchk.cpp
	$(CXX) $(ASANFLAGS) -o wasmchk_asan src/wasmchk.cpp
	WASMCHK_BIN=./wasmchk_asan python3 -B -m unittest discover -s tests -p 'test_*.py'
	rm -f wasmchk_asan

test: wasmchk
	python3 -B -m unittest discover -s tests -p 'test_*.py'

clean:
	rm -f wasmchk wasmchk_asan
