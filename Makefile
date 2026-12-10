CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: regexnfa

regexnfa: src/regexnfa.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

regexnfa_asan: src/regexnfa.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: regexnfa
	python3 tests/test_basic.py

asan: regexnfa_asan
	python3 tests/test_asan.py

clean:
	rm -f regexnfa regexnfa_asan *.o
