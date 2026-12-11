CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: edmonds

edmonds: src/edmonds.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

edmonds_asan: src/edmonds.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: edmonds
	python3 tests/test_basic.py

asan: edmonds_asan
	python3 tests/test_asan.py

clean:
	rm -f edmonds edmonds_asan
	rm -rf edmonds_asan.dSYM
