CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
CSTD := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer

ifeq ($(shell uname -s),Darwin)
LIB := libdistcmp.dylib
LIB_FLAGS := -dynamiclib
LEAKS := 0
else
LIB := libdistcmp.so
LIB_FLAGS := -shared
LEAKS := 1
endif

all: $(LIB)

distcmp.o: src/distcmp.c src/distcmp.h
	$(CC) $(CSTD) $(CFLAGS) -fPIC -c -o $@ src/distcmp.c

$(LIB): distcmp.o
	$(CC) $(LIB_FLAGS) -o $@ distcmp.o -lm

distcmp_asan.o: src/distcmp.c src/distcmp.h
	$(CC) $(CSTD) $(SAN) -fPIC -c -o $@ src/distcmp.c

asan_driver_asan.o: tests/asan_driver.c src/distcmp.h
	$(CC) $(CSTD) $(SAN) -c -o $@ tests/asan_driver.c

native_asan: distcmp_asan.o asan_driver_asan.o
	$(CC) $(SAN) -o $@ distcmp_asan.o asan_driver_asan.o -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	mkdir -p .tmp
	TMPDIR="$(CURDIR)/.tmp" $(PYTHON) -B -m unittest discover -s tests

bench: all
	mkdir -p .tmp/bench
	$(PYTHON) -B distcmp.py gen .tmp/bench/readings.bin --rows 500000 && \
		$(PYTHON) -B distcmp.py bench .tmp/bench/readings.bin

clean:
	rm -f $(LIB) native_asan
	rm -f distcmp.o distcmp_asan.o asan_driver_asan.o
	rm -rf native_asan.dSYM .tmp

.PHONY: all test asan bench clean
