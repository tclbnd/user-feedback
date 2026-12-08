CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
export TEST_TMP := $(CURDIR)/.tmp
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
	@mkdir -p $(TMPDIR)
	python3 -B tests/test_basic.py

asan: binmod_asan
	@mkdir -p $(TMPDIR)
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

malformed: binmod binmod_asan
	@mkdir -p $(TMPDIR)
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_malformed.py

bench: binmod
	@mkdir -p $(TMPDIR)
	./binmod bench

clean:
	rm -f binmod binmod_asan bench_tmp.bmd
	rm -rf binmod_asan.dSYM $(TMPDIR)

.PHONY: all test asan malformed bench clean
