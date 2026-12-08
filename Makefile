CC ?= cc
PYTHON ?= python3
export TMPDIR := $(CURDIR)/.tmp
PY_INCLUDE := $(shell $(PYTHON) -B -c 'from pathlib import Path; import sys,sysconfig; options=[sysconfig.get_path("include"),sysconfig.get_config_var("INCLUDEPY"),Path(sys.base_prefix)/"Headers"]; print(next((p for p in options if p and (Path(p)/"Python.h").is_file()), options[0]))')
COMMON := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all
ifeq ($(shell uname -s),Darwin)
SHARED := -dynamiclib -undefined dynamic_lookup
else
SHARED := -shared
endif

all: libcorrcore.dylib

libcorrcore.dylib: src/core.c src/core.h src/module.c Makefile
	@mkdir -p "$(TMPDIR)"
	$(CC) $(COMMON) -O3 -fPIC $(SHARED) -I"$(PY_INCLUDE)" -o $@ src/core.c src/module.c -lm

corr_asan: src/core.c src/core.h src/asan_driver.c Makefile
	@mkdir -p "$(TMPDIR)"
	$(CC) $(COMMON) $(SAN) -o $@ src/core.c src/asan_driver.c -lm

corr_bench: src/core.c src/core.h src/bench_driver.c Makefile
	@mkdir -p "$(TMPDIR)"
	$(CC) $(COMMON) -O3 -o $@ src/core.c src/bench_driver.c -lm

bench-native: corr_bench
	./corr_bench

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	$(PYTHON) -B corrmat.py bench

asan: corr_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./corr_asan

clean:
	$(RM) libcorrcore.dylib corr_asan corr_bench
	$(RM) -r corr_asan.dSYM corr_bench.dSYM .tmp

.PHONY: all test bench bench-native asan clean
