CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: earley

earley: src/earley.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

earley_asan: src/earley.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: earley
	python3 tests/test_basic.py

asan: earley_asan
	python3 tests/test_asan.py

clean:
	rm -f earley earley_asan
	rm -rf earley_asan.dSYM
