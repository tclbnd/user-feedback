CXX := clang++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: compactgc

compactgc: src/compactgc.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

compactgc_asan: src/compactgc.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: compactgc
	python3 -B tests/test_basic.py

asan: compactgc_asan
	python3 -B tests/test_asan.py

clean:
	rm -rf compactgc compactgc_asan *.dSYM __pycache__ tests/__pycache__ .demo_*.ops

.PHONY: all test asan clean
