CC ?= cc
CFLAGS ?= -O3
C11 := -std=c11 -Wall -Wextra -Wpedantic
LIB := libsurvcore.dylib
PY := python3 -B
export TMPDIR := $(CURDIR)/.tmp

all: $(LIB)

$(LIB): src/survcore.c src/survcore.h
	@mkdir -p $(TMPDIR)
	$(CC) $(C11) $(CFLAGS) -fPIC -shared -o $@ src/survcore.c -lm

asan: src/survcore.c src/survcore.h tools/asan_main.c
	@mkdir -p $(TMPDIR)
	$(CC) $(C11) -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer \
		-o survcore_asan src/survcore.c tools/asan_main.c -lm
	UBSAN_OPTIONS=halt_on_error=1 ASAN_OPTIONS=halt_on_error=1:detect_leaks=0 ./survcore_asan

test: all
	$(PY) -m unittest discover -s tests

bench: all
	$(PY) survstat.py bench --rows 400000

clean:
	rm -f $(LIB) survcore_asan
	rm -rf survcore_asan.dSYM .tmp

.PHONY: all asan test bench clean
