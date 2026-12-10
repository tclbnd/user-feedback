CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -pthread -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -pthread -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: ebrhash

ebrhash: src/ebrhash.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

ebrhash_asan: src/ebrhash.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: ebrhash
	python3 -B tests/test_basic.py

asan: ebrhash_asan
	python3 -B tests/test_asan.py

bench: ebrhash
	./ebrhash bench

clean:
	rm -f ebrhash ebrhash_asan
	rm -rf ebrhash_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
