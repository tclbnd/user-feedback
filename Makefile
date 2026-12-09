CC ?= cc
PYTHON ?= python3
CFLAGS := -std=c11 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer
SRC := src/energy.c
HDR := src/energy.h
LIB := libenergy.so

all: $(LIB)

$(LIB): $(SRC) $(HDR)
	$(CC) $(CFLAGS) -fPIC -shared -o $@ $(SRC) -lm

native_asan: $(SRC) $(HDR) src/asan_driver.c
	$(CC) $(ASAN_FLAGS) -o $@ $(SRC) src/asan_driver.c -lm

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	$(PYTHON) -B energystat.py bench

asan: native_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM

.PHONY: all test bench asan clean
