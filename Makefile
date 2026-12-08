CC ?= clang
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: tarpack

tarpack: src/tarpack.c
	$(CC) $(CFLAGS) -o $@ src/tarpack.c

tarpack_asan: src/tarpack.c
	$(CC) $(ASAN_FLAGS) -o $@ src/tarpack.c

test: tarpack
	python3 -B tests/test_basic.py

bench: tarpack
	./tarpack bench

asan: tarpack_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B tests/test_asan.py

clean:
	rm -f tarpack tarpack_asan bench_tmp.ark
	rm -rf tarpack_asan.dSYM

.PHONY: all test bench asan clean
