CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: zarpack

zarpack: src/zarpack.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/zarpack.c

zarpack_asan: src/zarpack.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/zarpack.c

test: zarpack
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: zarpack_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: zarpack
	./zarpack bench

clean:
	rm -f zarpack zarpack_asan bench_tmp.zar
	rm -rf zarpack_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
