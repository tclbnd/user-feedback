CXX ?= clang++
export TMPDIR := $(CURDIR)/.tmp
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -pthread
ASAN_FLAGS := -std=c++17 -O1 -g -Wall -Wextra -pthread -fsanitize=address,undefined -fno-omit-frame-pointer

all: pagewal

pagewal: src/pagewal.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) -o $@ src/pagewal.cpp

pagewal_asan: src/pagewal.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASAN_FLAGS) -o $@ src/pagewal.cpp

test: pagewal
	python3 -B tests/test_basic.py

bench: pagewal
	./pagewal bench bench_db_tmp
	rm -rf bench_db_tmp

asan: pagewal_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

clean:
	rm -f pagewal pagewal_asan
	rm -rf pagewal_asan.dSYM bench_db_tmp $(TMPDIR)

.PHONY: all test bench asan clean
