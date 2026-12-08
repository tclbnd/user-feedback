CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: bencodez

bencodez: src/bencodez.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/bencodez.c

bencodez_asan: src/bencodez.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/bencodez.c

test: bencodez
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: bencodez_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: bencodez
	./bencodez bench

clean:
	rm -f bencodez bencodez_asan bench_tmp.bcz
	rm -rf bencodez_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
