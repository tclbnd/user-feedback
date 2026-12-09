CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
CSTD := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer

ifeq ($(shell uname -s),Darwin)
LIB := librankshift.dylib
LIB_FLAGS := -dynamiclib
LEAKS := 0
else
LIB := librankshift.so
LIB_FLAGS := -shared
LEAKS := 1
endif

all: $(LIB)

$(LIB): src/rankshift.c src/rankshift.h
	$(CC) $(CSTD) $(CFLAGS) $(LIB_FLAGS) -fPIC -o $@ src/rankshift.c -lm

native_asan: src/rankshift.c src/rankshift.h tests/asan_driver.c
	$(CC) $(CSTD) $(SAN) -o $@ src/rankshift.c tests/asan_driver.c -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	@d=$$(mktemp -d); trap 'rm -rf "$$d"' EXIT; \
		$(PYTHON) -B rankshift.py gen "$$d/readings.bin" --rows 500000 && \
		$(PYTHON) -B rankshift.py bench "$$d/readings.bin"

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM

.PHONY: all test asan bench clean
