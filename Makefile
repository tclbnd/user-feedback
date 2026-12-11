CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: earley

earley: src/earley.cpp
	$(CXX) $(CXXFLAGS) -c $< -o earley.o
	$(CXX) earley.o -o $@

earley_asan: src/earley.cpp
	$(CXX) $(ASANFLAGS) -c $< -o earley_asan.o
	$(CXX) $(ASANFLAGS) earley_asan.o -o $@

TEST_TMP := $(CURDIR)/.testtmp

test: earley
	mkdir -p $(TEST_TMP)
	TMPDIR=$(TEST_TMP) python3 tests/test_basic.py

asan: earley_asan
	mkdir -p $(TEST_TMP)
	TMPDIR=$(TEST_TMP) python3 tests/test_asan.py

clean:
	rm -f earley earley_asan earley.o earley_asan.o
	rm -rf earley_asan.dSYM $(TEST_TMP)
