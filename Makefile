CXX ?= clang++
export TMPDIR := $(CURDIR)/.tmp
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -pthread
ASAN_FLAGS := -std=c++17 -O1 -g -Wall -Wextra -pthread -fsanitize=address,undefined -fno-omit-frame-pointer

all: ringwal

ringwal: src/ringwal.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) -o $@ src/ringwal.cpp

ringwal_asan: src/ringwal.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASAN_FLAGS) -o $@ src/ringwal.cpp

test: ringwal
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: ringwal_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: ringwal
	rm -rf .bench_ringwal_tmp
	./ringwal bench .bench_ringwal_tmp
	rm -rf .bench_ringwal_tmp

clean:
	rm -f ringwal ringwal_asan
	rm -rf ringwal_asan.dSYM .bench_ringwal_tmp $(TMPDIR)

.PHONY: all test asan bench clean
