CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: cborz

cborz: src/cborz.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/cborz.c

cborz_asan: src/cborz.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/cborz.c

test: cborz
	python3 -B -m unittest discover -s tests -p "test_basic.py"
	python3 -B -m unittest discover -s tests -p "test_strict.py"

asan: cborz_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_strict.py"

bench: cborz
	./cborz bench

clean:
	rm -f cborz cborz_asan bench_tmp.cbz
	rm -rf cborz_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
