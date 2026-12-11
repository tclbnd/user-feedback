CXX ?= g++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Werror

all: rv32trace

rv32trace: src/rv32trace.cpp
	$(CXX) $(CXXFLAGS) -o rv32trace src/rv32trace.cpp

asan: src/rv32trace.cpp
	$(CXX) $(ASANFLAGS) -o rv32trace_asan src/rv32trace.cpp
	python3 tests/test_asan.py

test: rv32trace
	python3 tests/test_basic.py

clean:
	rm -rf rv32trace rv32trace_asan rv32trace_asan.dSYM *.o

.PHONY: all asan test clean
