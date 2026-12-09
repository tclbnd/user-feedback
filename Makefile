CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
C11 := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer

ifeq ($(shell uname -s),Darwin)
LIB := libgeom.dylib
SHARED := -dynamiclib
LEAKS := 0
else
LIB := libgeom.so
SHARED := -shared
LEAKS := 1
endif

all: $(LIB)

$(LIB): src/geom.c src/geom.h
	$(CC) $(C11) $(CFLAGS) $(SHARED) -fPIC -o $@ src/geom.c -lm

native_asan: src/geom.c src/geom.h tests/asan_driver.c
	$(CC) $(C11) $(SAN) -o $@ src/geom.c tests/asan_driver.c -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	@file=$$(mktemp .geom-bench.XXXXXX); trap 'rm -f "$$file"' EXIT; \
	  $(PYTHON) -B geomstat.py gen "$$file" --rows 500000 && \
	  $(PYTHON) -B geomstat.py bench "$$file"

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM

.PHONY: all asan test bench clean
