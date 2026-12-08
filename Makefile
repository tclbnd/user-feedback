CC ?= clang
CSTD := -std=c11
WARN := -Wall -Wextra
LIB := libstatcore.dylib
PY := python3 -B

all: $(LIB)

$(LIB): src/statcore.c src/statcore.h
	$(CC) $(CSTD) -O3 $(WARN) -fPIC -shared -o $@ src/statcore.c -lm

asan: src/statcore.c src/statcore.h tools/asan_main.c
	$(CC) $(CSTD) -O1 -g $(WARN) -fsanitize=address,undefined -fno-omit-frame-pointer \
		-o statcore_asan src/statcore.c tools/asan_main.c -lm
	ASAN_OPTIONS=detect_leaks=0 ./statcore_asan

test: all
	$(PY) -m unittest discover -s tests

bench: all
	$(PY) stataudit.py bench --rows 500000

clean:
	rm -f $(LIB) statcore_asan bench_stream.bin asan_stream.bin
	rm -rf statcore_asan.dSYM

.PHONY: all asan test bench clean
