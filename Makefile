CC ?= clang
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: chunkstream

chunkstream: src/chunkstream.c
	$(CC) $(CFLAGS) -o $@ src/chunkstream.c

chunkstream_asan: src/chunkstream.c
	$(CC) $(ASAN_FLAGS) -o $@ src/chunkstream.c

test: chunkstream
	python3 -B tests/test_basic.py

bench: chunkstream
	./chunkstream bench

asan: chunkstream_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

clean:
	rm -f chunkstream chunkstream_asan bench_stream.http
	rm -rf chunkstream_asan.dSYM

.PHONY: all test bench asan clean
