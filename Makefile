CC ?= clang
PYTHON ?= python3
CSTD := -std=c11
WARN := -Wall -Wextra -Wpedantic
SOURCES := src/tscore.c src/tsfile.c
HEADERS := src/tscore.h src/tsfile.h
LIB := libtscore.dylib

all: $(LIB)

$(LIB): $(SOURCES) $(HEADERS)
	$(CC) $(CSTD) -O3 $(WARN) -ffp-contract=off -fPIC -shared -pthread -o $@ $(SOURCES) -lm

tscore_asan: $(SOURCES) $(HEADERS) tools/asan_main.c
	$(CC) $(CSTD) -O1 -g $(WARN) -ffp-contract=off -pthread \
		-fsanitize=address,undefined -fno-omit-frame-pointer -o $@ $(SOURCES) tools/asan_main.c -lm

asan: tscore_asan
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./tscore_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	$(PYTHON) -B tsaudit.py bench --rows 300000 --period 24

clean:
	rm -f $(LIB) tscore_asan
	rm -rf tscore_asan.dSYM

.PHONY: all asan test bench clean
