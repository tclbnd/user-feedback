CXX := clang++
export TMPDIR := $(CURDIR)/.tmp
CXXFLAGS := -std=c++17 -O3 -pthread -Wall -Wextra
ASAN_FLAGS := -std=c++17 -O1 -g -pthread -Wall -Wextra -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer

.PHONY: all asan test bench clean

all: lsmkv

lsmkv: lsmkv.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) lsmkv.cpp -o lsmkv

asan: lsmkv_asan

lsmkv_asan: lsmkv.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASAN_FLAGS) lsmkv.cpp -o lsmkv_asan

test: lsmkv
	python3 -B tests/test_basic.py

bench: lsmkv
	rm -rf .lsmkv_bench_db && mkdir -p .lsmkv_bench_db && ./lsmkv bench .lsmkv_bench_db && rm -rf .lsmkv_bench_db

clean:
	rm -rf lsmkv lsmkv_asan .lsmkv_bench_db $(TMPDIR)
