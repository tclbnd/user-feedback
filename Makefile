export TMPDIR := $(CURDIR)/.tmp

CC ?= clang
CFLAGS := -std=c11 -Wall -Wextra -Wpedantic
LIB := libcalcore.dylib
SOURCE := src/calcore.c
HEADERS := src/calcore.h
PY := python3 -B

all: $(LIB)

$(LIB): $(SOURCE) $(HEADERS)
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -O3 -fPIC -shared -o $@ $(SOURCE) -pthread -lm

asan: $(SOURCE) $(HEADERS) tools/asan_main.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer \
		-o calcore_asan $(SOURCE) tools/asan_main.c -pthread -lm
	ASAN_OPTIONS=detect_leaks=0 UBSAN_OPTIONS=halt_on_error=1 ./calcore_asan

test: all
	$(PY) -m unittest discover -s tests

bench: all
	$(PY) calstat.py bench --rows 400000

clean:
	rm -f $(LIB) calcore_asan
	rm -rf calcore_asan.dSYM .tmp

.PHONY: all asan test bench clean
