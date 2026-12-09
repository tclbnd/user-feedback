CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all

all: dnswire

dnswire: src/dnswire.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/dnswire.c

dnswire_asan: src/dnswire.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/dnswire.c

test: dnswire
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: dnswire_asan
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: dnswire
	./dnswire bench

clean:
	rm -f dnswire dnswire_asan .demo.dnsw
	rm -rf dnswire_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
