CXX ?= c++
CXXFLAGS ?= -O2
CPPFLAGS ?=
LDFLAGS ?=
PYTHON ?= python3
STANDARD := -std=c++17 -Wall -Wextra -pedantic
SANITIZE := -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer

.PHONY: all test bench asan clean

all: wasmvm

wasmvm: src/wasmvm.cpp
	$(CXX) $(CPPFLAGS) $(STANDARD) $(CXXFLAGS) $< $(LDFLAGS) -o $@

wasmvm_asan: src/wasmvm.cpp
	$(CXX) $(CPPFLAGS) $(STANDARD) -O1 -g $(SANITIZE) $< $(LDFLAGS) -o $@

test: wasmvm
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

bench: wasmvm
	./wasmvm bench

asan: wasmvm_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -m unittest discover -s tests -p test_asan.py

clean:
	$(PYTHON) -B -c 'from pathlib import Path; from shutil import rmtree; names = ("wasmvm", "wasmvm_asan"); [Path(n).unlink(missing_ok=True) for n in names]; [rmtree(p) for p in ("wasmvm.dSYM", "wasmvm_asan.dSYM", "tests/__pycache__") if Path(p).is_dir()]'
