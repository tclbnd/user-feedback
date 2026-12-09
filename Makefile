CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
CSTD := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer

ifeq ($(shell uname -s),Darwin)
LIB := libwass.dylib
LIB_FLAGS := -dynamiclib
LEAKS := 0
else
LIB := libwass.so
LIB_FLAGS := -shared
LEAKS := 1
endif

all: $(LIB)

$(LIB): src/wass.c src/wass.h
	$(CC) $(CSTD) $(CFLAGS) $(LIB_FLAGS) -fPIC -o $@ src/wass.c -lm

native_asan: src/wass.c src/wass.h tests/asan_driver.c
	$(CC) $(CSTD) $(SAN) -o $@ src/wass.c tests/asan_driver.c -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	@d=$$(mktemp -d); trap 'rm -rf "$$d"' EXIT; \
		$(PYTHON) -B wassstat.py gen "$$d/observations.bin" --rows 500000 && \
		$(PYTHON) -B wassstat.py bench "$$d/observations.bin"

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM

.PHONY: all test asan bench clean
