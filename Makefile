CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: imgchunk

imgchunk: src/imgchunk.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/imgchunk.c

imgchunk_asan: src/imgchunk.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/imgchunk.c

test: imgchunk
	python3 -B tests/test_basic.py

asan: imgchunk_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

bench: imgchunk
	./imgchunk bench

clean:
	rm -f imgchunk imgchunk_asan bench_tmp.pnx
	rm -rf imgchunk_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
