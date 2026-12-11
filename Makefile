CXX ?= g++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Werror

all: cdclsat

cdclsat: src/cdclsat.cpp
	$(CXX) $(CXXFLAGS) -o cdclsat src/cdclsat.cpp

asan: src/cdclsat.cpp
	$(CXX) $(ASANFLAGS) -o cdclsat_asan src/cdclsat.cpp
	python3 tests/test_asan.py

test: cdclsat
	python3 tests/test_basic.py

clean:
	rm -rf cdclsat cdclsat_asan cdclsat_asan.dSYM *.o

.PHONY: all asan test clean
