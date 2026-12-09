CXX ?= clang++
export TMPDIR := $(CURDIR)/.tmp
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -pthread
ASAN_FLAGS := -std=c++17 -O1 -g -Wall -Wextra -pthread -fsanitize=address,undefined -fno-omit-frame-pointer

all: mvccwal

mvccwal: src/mvccwal.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) -o $@ src/mvccwal.cpp

mvccwal_asan: src/mvccwal.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASAN_FLAGS) -o $@ src/mvccwal.cpp

test: mvccwal
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: mvccwal_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: mvccwal
	rm -rf .bench_db_tmp
	./mvccwal bench .bench_db_tmp
	rm -rf .bench_db_tmp

clean:
	rm -f mvccwal mvccwal_asan
	rm -rf mvccwal_asan.dSYM .bench_db_tmp $(TMPDIR)

.PHONY: all test asan bench clean
