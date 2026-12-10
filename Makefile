CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: satcdcl

satcdcl: src/satcdcl.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

satcdcl_asan: src/satcdcl.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: satcdcl
	python3 tests/test_basic.py

asan: satcdcl_asan
	python3 tests/test_asan.py

clean:
	rm -f satcdcl satcdcl_asan *.o
