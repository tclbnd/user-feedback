CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: msgpackx

msgpackx: src/msgpackx.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/msgpackx.c

msgpackx_asan: src/msgpackx.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/msgpackx.c

test: msgpackx
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: msgpackx_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: msgpackx
	./msgpackx bench

clean:
	rm -f msgpackx msgpackx_asan .bench_tmp.mpk
	rm -rf msgpackx_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
