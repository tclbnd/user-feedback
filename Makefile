CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: diffpack

diffpack: src/diffpack.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/diffpack.c

diffpack_asan: src/diffpack.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/diffpack.c

test: diffpack
	python3 -B -m unittest discover -s tests -p "test_basic.py"
	python3 -B -m unittest discover -s tests -p "test_malformed.py"

asan: diffpack_asan
	ASAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p "test_asan.py"
	DIFFPACK_BIN=$(CURDIR)/diffpack_asan ASAN_OPTIONS=halt_on_error=1 \
		python3 -B -m unittest discover -s tests -p "test_malformed.py"

bench: diffpack
	./diffpack bench

clean:
	rm -f diffpack diffpack_asan bench_tmp.dfp
	rm -rf diffpack_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
