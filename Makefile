CXX ?= g++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Werror

all: rangedel

rangedel: src/rangedel.cpp
	$(CXX) $(CXXFLAGS) -o rangedel src/rangedel.cpp

asan: src/rangedel.cpp
	$(CXX) $(ASANFLAGS) -o rangedel_asan src/rangedel.cpp
	python3 tests/test_asan.py

test: rangedel
	python3 tests/test_basic.py

clean:
	rm -rf rangedel rangedel_asan rangedel_asan.dSYM *.o

.PHONY: all asan test clean
