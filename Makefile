CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: packidx

packidx: src/packidx.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/packidx.c

packidx_asan: src/packidx.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/packidx.c

test: packidx
	python3 -B tests/test_basic.py

asan: packidx_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

bench: packidx
	./packidx bench

clean:
	rm -f packidx packidx_asan bench_tmp.idx3 bench_tmp.tsv
	rm -rf packidx_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
