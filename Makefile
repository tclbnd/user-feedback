CXX ?= c++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: mincostflow

mincostflow: src/mincostflow.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

mincostflow_asan: src/mincostflow.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: mincostflow
	python3 -B tests/test_basic.py

asan: mincostflow_asan
	python3 -B tests/test_asan.py

clean:
	rm -f mincostflow mincostflow_asan
	rm -rf mincostflow.dSYM mincostflow_asan.dSYM

.PHONY: all test asan clean
