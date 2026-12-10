CC ?= clang
CSTD := -std=c11
WARN := -Wall -Wextra
LIB := libcovcore.dylib
PY := python3 -B

all: $(LIB)

$(LIB): src/covcore.c src/covcore.h
	$(CC) $(CSTD) -O3 $(WARN) -fPIC -shared -o $@ src/covcore.c -lm

asan: src/covcore.c src/covcore.h tools/asan_main.c
	$(CC) $(CSTD) -O1 -g $(WARN) -fsanitize=address,undefined -fno-omit-frame-pointer \
		-o covcore_asan src/covcore.c tools/asan_main.c -lm
	ASAN_OPTIONS=detect_leaks=0 ./covcore_asan

test: all
	$(PY) -m unittest discover -s tests

bench: all
	$(PY) covrank.py bench --rows 250000 --cols 12

clean:
	rm -f $(LIB) covcore_asan bench_mat.bin
	rm -rf covcore_asan.dSYM

.PHONY: all asan test bench clean
