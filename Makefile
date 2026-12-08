CXX := clang++
export TMPDIR := $(CURDIR)/.tmp
CXXFLAGS := -std=c++17 -O3 -pthread -Wall -Wextra
ASAN_FLAGS := -std=c++17 -O1 -g -pthread -Wall -Wextra -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer

.PHONY: all asan test test-native bench clean trace trace_asan

all: lsmkv

lsmkv: lsmkv.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) lsmkv.cpp -o lsmkv

asan: lsmkv_asan

lsmkv_asan: lsmkv.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASAN_FLAGS) lsmkv.cpp -o lsmkv_asan

trace: lsmkv_trace

lsmkv_trace: lsmkv.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) -DLSM_TRACE lsmkv.cpp -o lsmkv_trace

trace_asan: lsmkv_trace_asan

lsmkv_trace_asan: lsmkv.cpp
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASAN_FLAGS) -DLSM_TRACE lsmkv.cpp -o lsmkv_trace_asan

test: lsmkv
	python3 -B tests/test_basic.py

test-native:
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) -I src tests/test_lsm.cpp src/lsm.cpp src/disk.cpp -o test_lsm_native
	./test_lsm_native

test-native-asan:
	@mkdir -p $(TMPDIR)
	$(CXX) $(ASAN_FLAGS) -I src tests/test_lsm.cpp src/lsm.cpp src/disk.cpp -o test_lsm_native_asan
	./test_lsm_native_asan

bench: lsmkv
	rm -rf .lsmkv_bench_db && mkdir -p .lsmkv_bench_db && ./lsmkv bench .lsmkv_bench_db && rm -rf .lsmkv_bench_db

clean:
	rm -rf lsmkv lsmkv_asan lsmkv_trace lsmkv_trace_asan test_lsm_native test_lsm_native_asan \
		lsmkv_asan.dSYM test_lsm_native_asan.dSYM .lsmkv_bench_db $(TMPDIR)
