CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: datalog

datalog: src/datalog.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

datalog_asan: src/datalog.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: datalog
	python3 tests/test_basic.py

asan: datalog_asan
	python3 tests/test_asan.py

clean:
	rm -f datalog datalog_asan
	rm -rf datalog_asan.dSYM
