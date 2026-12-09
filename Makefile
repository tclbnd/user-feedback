CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: ssejson

ssejson: src/ssejson.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/ssejson.c

ssejson_asan: src/ssejson.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/ssejson.c

test: ssejson
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: ssejson_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: ssejson
	./ssejson bench

clean:
	rm -f ssejson ssejson_asan bench_tmp.sse
	rm -rf ssejson_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
