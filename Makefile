CXX ?= g++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Werror

all: rangedel

rangedel: src/rangedel.cpp
	$(CXX) $(CXXFLAGS) -c -o rangedel.o src/rangedel.cpp
	$(CXX) $(CXXFLAGS) -o rangedel rangedel.o

asan: src/rangedel.cpp
	$(CXX) $(ASANFLAGS) -c -o rangedel_asan.o src/rangedel.cpp
	$(CXX) $(ASANFLAGS) -o rangedel_asan rangedel_asan.o
	python3 tests/test_asan.py

test: rangedel
	python3 tests/test_basic.py

clean:
	rm -rf rangedel rangedel_asan rangedel_asan.dSYM *.o

.PHONY: all asan test clean
