CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all

all: h2stream

h2stream: src/h2stream.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/h2stream.c

h2stream_asan: src/h2stream.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/h2stream.c

test: h2stream
	python3 -B -m unittest discover -s tests -p "test_basic.py"

check: h2stream
	python3 -B -m unittest discover -s tests -p "test_*.py"

asan: h2stream_asan
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p "test_asan.py"

asan-check: h2stream_asan
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p "test_*.py"

bench: h2stream
	./h2stream bench

clean:
	rm -f h2stream h2stream_asan .demo.h2
	rm -rf h2stream_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
