CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: rpccodec

rpccodec: src/rpccodec.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/rpccodec.c

rpccodec_asan: src/rpccodec.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/rpccodec.c

test: rpccodec
	python3 -B tests/test_basic.py

bench: rpccodec
	./rpccodec bench

asan: rpccodec_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

clean:
	rm -f rpccodec rpccodec_asan bench_tmp.rpk
	rm -rf rpccodec_asan.dSYM $(TMPDIR)

.PHONY: all test bench asan clean
