CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: ndjsonrpc

ndjsonrpc: src/ndjsonrpc.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/ndjsonrpc.c

ndjsonrpc_asan: src/ndjsonrpc.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/ndjsonrpc.c

test: ndjsonrpc
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: ndjsonrpc_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: ndjsonrpc
	./ndjsonrpc bench

clean:
	rm -f ndjsonrpc ndjsonrpc_asan bench_tmp.rpc
	rm -rf ndjsonrpc_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
