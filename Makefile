CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: wasmchk

wasmchk: src/wasmchk.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/wasmchk.c

wasmchk_asan: src/wasmchk.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/wasmchk.c

test: wasmchk
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: wasmchk_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: wasmchk
	./wasmchk bench

clean:
	rm -f wasmchk wasmchk_asan .bench_tmp.wasm
	rm -rf wasmchk_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
