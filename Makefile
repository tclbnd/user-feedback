CC ?= clang
PYTHON ?= python3
CFLAGS := -std=c11 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer
SOURCES := src/rank.c
HEADERS := src/rank.h
LIB := librankcore.so

all: $(LIB)

$(LIB): $(SOURCES) $(HEADERS)
	$(CC) $(CFLAGS) -fPIC -shared -o $@ $(SOURCES) -lm

native_asan: $(SOURCES) $(HEADERS) tests/asan_driver.c
	$(CC) $(ASAN_FLAGS) -Isrc -o $@ $(SOURCES) tests/asan_driver.c -lm

test: all
	$(PYTHON) -B -m unittest

bench: all
	$(PYTHON) -B rankstat.py bench

asan: native_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM

.PHONY: all test bench asan clean
