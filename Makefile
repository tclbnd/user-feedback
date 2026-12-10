CC ?= clang
CSTD := -std=c11
WARN := -Wall -Wextra
LIB := libdriftcore.dylib
PY := python3 -B

all: $(LIB)

$(LIB): src/driftcore.c src/driftcore.h
	$(CC) $(CSTD) -O3 $(WARN) -fPIC -shared -o $@ src/driftcore.c -lm

asan: src/driftcore.c src/driftcore.h tools/asan_main.c
	$(CC) $(CSTD) -O1 -g $(WARN) -fsanitize=address,undefined -fno-omit-frame-pointer \
		-o driftcore_asan src/driftcore.c tools/asan_main.c -lm
	ASAN_OPTIONS=detect_leaks=0 ./driftcore_asan

test: all
	$(PY) -m unittest discover -s tests

bench: all
	$(PY) driftstat.py bench --rows 400000

clean:
	rm -f $(LIB) driftcore_asan bench_ref.bin bench_cur.bin
	rm -rf driftcore_asan.dSYM

.PHONY: all asan test bench clean
