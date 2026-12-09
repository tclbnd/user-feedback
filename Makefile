CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all

all: wsstream

wsstream: src/wsstream.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/wsstream.c

wsstream_asan: src/wsstream.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/wsstream.c

test: wsstream
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: wsstream_asan
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: wsstream
	./wsstream bench

clean:
	rm -f wsstream wsstream_asan .demo.ws
	rm -rf wsstream_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
