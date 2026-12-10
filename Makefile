CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: cssflex

cssflex: src/cssflex.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

cssflex_asan: src/cssflex.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: cssflex
	python3 tests/test_basic.py

asan: cssflex_asan
	python3 tests/test_asan.py

clean:
	rm -f cssflex cssflex_asan
	rm -rf cssflex_asan.dSYM
