CC ?= clang
PYTHON ?= python3
CFLAGS := -std=c11 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer
SOURCES := src/anova.c
HEADERS := $(wildcard src/*.h)
LIB := libanovacore.dylib

export TMPDIR := $(CURDIR)/.tmp

all: $(LIB)

$(LIB): $(SOURCES) $(HEADERS)
	@mkdir -p "$(TMPDIR)"
	$(CC) $(CFLAGS) -fPIC -shared -o $@ $(SOURCES) -lm

native_asan: $(SOURCES) $(HEADERS) src/asan_driver.c
	@mkdir -p "$(TMPDIR)"
	$(CC) $(ASAN_FLAGS) -o $@ $(SOURCES) src/asan_driver.c -lm

test: all
	$(PYTHON) -B -m unittest discover -s tests

asan: native_asan
	ASAN_OPTIONS=detect_leaks=0:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

bench: all
	$(PYTHON) -B anovastat.py bench

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM .tmp

.PHONY: all test asan bench clean
