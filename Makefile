CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic
HEADERS := src/dl_common.hpp src/dl_parse.hpp src/dl_engine.hpp src/dl_bench.hpp

.PHONY: all test asan clean

all: datalog

datalog: src/datalog.cpp $(HEADERS)
	$(CXX) $(CXXFLAGS) -c $< -o datalog.o
	$(CXX) $(CXXFLAGS) datalog.o -o $@

datalog_asan: src/datalog.cpp $(HEADERS)
	$(CXX) $(ASAN_FLAGS) -c $< -o datalog_asan.o
	$(CXX) $(ASAN_FLAGS) datalog_asan.o -o $@

test: datalog
	mkdir -p .tmp-test
	TMPDIR=$(CURDIR)/.tmp-test python3 tests/test_basic.py

asan: datalog_asan
	mkdir -p .tmp-test
	TMPDIR=$(CURDIR)/.tmp-test python3 tests/test_asan.py

clean:
	rm -f datalog datalog_asan datalog.o datalog_asan.o
	rm -rf datalog_asan.dSYM
