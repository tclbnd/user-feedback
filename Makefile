CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: walpack

walpack: src/walpack.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/walpack.c

walpack_asan: src/walpack.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/walpack.c

test: walpack
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: walpack_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: walpack
	./walpack bench

clean:
	rm -f walpack walpack_asan bench_tmp.wpk
	rm -rf walpack_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
