CC ?= clang
PYTHON ?= python3
CSTD := -std=c11
WARN := -Wall -Wextra -Wpedantic
SOURCES := src/bmcore.c src/bmengine.c src/bmgen.c
HEADERS := src/bmcore.h
LIB := libbm25core.dylib

export TMPDIR := $(CURDIR)/.tmp

all: $(LIB)

$(LIB): $(SOURCES) $(HEADERS)
	@mkdir -p $(TMPDIR)
	$(CC) $(CSTD) -O3 $(WARN) -fPIC -shared -o $@ $(SOURCES) -lm

bm25core_asan: $(SOURCES) $(HEADERS) tools/asan_main.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CSTD) -O1 -g $(WARN) -Isrc -fsanitize=address,undefined -fno-omit-frame-pointer \
		-o $@ $(SOURCES) tools/asan_main.c -lm
asan: bm25core_asan
	@mkdir -p $(TMPDIR)
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./bm25core_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	$(PYTHON) -B bm25idx.py bench --docs 200000 --updates 10000 --queries 2000

clean:
	rm -f $(LIB) bm25core_asan
	rm -rf bm25core_asan.dSYM .tmp .bm25idx-bench

.PHONY: all asan test bench clean
