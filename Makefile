CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
CSTD := -std=c11 -Wall -Wextra -Wpedantic
SAN_FLAGS := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
ifeq ($(shell uname -s),Darwin)
LIB := libevtcore.dylib
LIB_FLAGS := -dynamiclib
ASAN_LEAKS := 0
else
LIB := libevtcore.so
LIB_FLAGS := -shared
ASAN_LEAKS := 1
endif

all: $(LIB)

$(LIB): src/evt.c src/evt.h
	$(CC) $(CSTD) $(CFLAGS) -fPIC -c src/evt.c -o evt.o
	$(CC) $(CSTD) $(CFLAGS) $(LIB_FLAGS) -o $@ evt.o -lm

native_asan: src/evt.c src/evt.h src/asan_driver.c
	$(CC) $(CSTD) $(SAN_FLAGS) -c src/evt.c -o asan_evt.o
	$(CC) $(CSTD) $(SAN_FLAGS) -c src/asan_driver.c -o asan_drv.o
	$(CC) $(CSTD) $(SAN_FLAGS) -o $@ asan_evt.o asan_drv.o -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(ASAN_LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	$(PYTHON) -B evtstat.py bench

clean:
	rm -f $(LIB) native_asan evt.o asan_evt.o asan_drv.o
	rm -rf native_asan.dSYM

.PHONY: all asan test bench clean
