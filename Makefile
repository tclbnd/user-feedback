CC ?= clang
CSTD := -std=c11
WARN := -Wall -Wextra
LIB := librobcore.dylib
PY := python3 -B

all: $(LIB)

$(LIB): src/robcore.c src/robcore.h
	$(CC) $(CSTD) -O3 $(WARN) -fPIC -shared -pthread -o $@ src/robcore.c -lm

asan: src/robcore.c src/robcore.h tools/asan_main.c
	$(CC) $(CSTD) -O1 -g $(WARN) -fsanitize=address,undefined -fno-omit-frame-pointer \
		-o robcore_asan src/robcore.c tools/asan_main.c -pthread -lm
	UBSAN_OPTIONS=halt_on_error=1 ASAN_OPTIONS=detect_leaks=0 ./robcore_asan

test: all
	$(PY) -m unittest discover -s tests

bench: all
	$(PY) robreg.py bench --rows 250000 --cols 10

clean:
	rm -f $(LIB) robcore_asan
	rm -rf robcore_asan.dSYM

.PHONY: all asan test bench clean
