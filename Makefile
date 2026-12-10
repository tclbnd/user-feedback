CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: hashjoin

hashjoin: src/hashjoin.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

hashjoin_asan: src/hashjoin.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: hashjoin
	python3 -B tests/test_basic.py

asan: hashjoin_asan
	python3 -B tests/test_asan.py

bench: hashjoin
	./hashjoin bench

clean:
	rm -f hashjoin hashjoin_asan
	rm -rf hashjoin_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
