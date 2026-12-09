CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
CSTD := -std=c11 -Wall -Wextra -Wpedantic
SOURCES := $(wildcard src/*.c)
HEADERS := $(wildcard src/*.h)
SAN_FLAGS := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
ifeq ($(shell uname -s),Darwin)
LIB := libmstat.dylib
LIB_FLAGS := -dynamiclib
ASAN_LEAKS := 0
else
LIB := libmstat.so
LIB_FLAGS := -shared
ASAN_LEAKS := 1
endif

all: $(LIB)

$(LIB): $(SOURCES) $(HEADERS)
	$(CC) $(CSTD) $(CFLAGS) $(LIB_FLAGS) -fPIC -o $@ $(SOURCES) -lm

native_asan: $(SOURCES) $(HEADERS) tests/asan_driver.c
	$(CC) $(CSTD) $(SAN_FLAGS) -Isrc -o $@ $(SOURCES) tests/asan_driver.c -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(ASAN_LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	$(PYTHON) -B mstat.py bench

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM

.PHONY: all asan test bench clean
