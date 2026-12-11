CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: cborsec

cborsec: src/cborsec.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

cborsec_asan: src/cborsec.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: cborsec
	python3 tests/test_basic.py

asan: cborsec_asan
	python3 tests/test_asan.py

clean:
	rm -f cborsec cborsec_asan
	rm -rf cborsec_asan.dSYM
