CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: binmod

binmod: src/binmod.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/binmod.c

binmod_asan: src/binmod.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/binmod.c

test: binmod
	python3 -B tests/test_basic.py

asan: binmod_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

bench: binmod
	./binmod bench

clean:
	rm -f binmod binmod_asan bench_tmp.bmd
	rm -rf binmod_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
