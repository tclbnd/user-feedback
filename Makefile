CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all

all: asnpack

asnpack: src/asnpack.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/asnpack.c

asnpack_asan: src/asnpack.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/asnpack.c

test: asnpack
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: asnpack_asan
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: asnpack
	./asnpack bench

clean:
	rm -f asnpack asnpack_asan .demo.asnp
	rm -rf asnpack_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
