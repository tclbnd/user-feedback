CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
WARN = -std=c11 -Wall -Wextra -Wpedantic
CORE = $(wildcard src/*.c)
HEADERS = $(wildcard src/*.h)
ifeq ($(shell uname -s),Darwin)
LIB = liblocreg.dylib
SHARED = -dynamiclib
LEAKS = 0
else
LIB = liblocreg.so
SHARED = -shared
LEAKS = 1
endif

all: $(LIB)

$(LIB): $(CORE) $(HEADERS)
	$(CC) $(WARN) $(CFLAGS) $(SHARED) -fPIC -o $@ $(CORE) -lm

native_asan: $(CORE) $(HEADERS) tests/asan_driver.c
	$(CC) $(WARN) -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Isrc -o $@ $(CORE) tests/asan_driver.c -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM

.PHONY: all asan test clean
