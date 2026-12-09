CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: tlsrec

tlsrec: src/tlsrec.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/tlsrec.c

tlsrec_asan: src/tlsrec.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/tlsrec.c

test: tlsrec
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: tlsrec_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: tlsrec
	./tlsrec bench

clean:
	rm -f tlsrec tlsrec_asan .bench_tmp.bin
	rm -rf tlsrec_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
