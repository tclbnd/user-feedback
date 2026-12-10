CXX ?= c++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: bptwal

bptwal: src/bptwal.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

bptwal_asan: src/bptwal.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: bptwal
	python3 -B tests/test_basic.py
	python3 -B tests/test_edge.py
	python3 -B tests/test_fuzz.py

asan: bptwal_asan
	python3 -B tests/test_asan.py
	BPTWAL_BIN=bptwal_asan python3 -B tests/test_edge.py
	BPTWAL_BIN=bptwal_asan python3 -B tests/test_fuzz.py

clean:
	rm -f bptwal bptwal_asan
	rm -rf bptwal.dSYM bptwal_asan.dSYM

.PHONY: all test asan clean
