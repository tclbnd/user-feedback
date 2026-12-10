CXX ?= c++
CPPFLAGS ?=
CXXFLAGS ?=
LDFLAGS ?=
LDLIBS ?=
COMMON := -std=c++17 -Wall -Wextra -Wpedantic -pthread
SOURCE := src/tsgorilla.cpp

.PHONY: all test asan bench clean
all: tsgorilla

tsgorilla: $(SOURCE) Makefile
	$(CXX) $(CPPFLAGS) $(COMMON) -O3 -DNDEBUG $(CXXFLAGS) $(SOURCE) $(LDFLAGS) $(LDLIBS) -o $@

tsgorilla_asan: $(SOURCE) Makefile
	$(CXX) $(CPPFLAGS) $(COMMON) -O1 -g $(CXXFLAGS) -fsanitize=address,undefined -fno-omit-frame-pointer $(SOURCE) $(LDFLAGS) $(LDLIBS) -o $@

test: tsgorilla
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: tsgorilla_asan
	ASAN_OPTIONS=abort_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 python3 -B -m unittest discover -s tests -p test_asan.py

bench: tsgorilla
	python3 -B -c 'import subprocess, tempfile; db = tempfile.TemporaryDirectory(prefix=".bench-db.", dir="."); raise SystemExit(subprocess.call(["./tsgorilla", "bench", db.name]))'

clean:
	python3 -B -c 'import pathlib, shutil; paths = map(pathlib.Path, ("tsgorilla", "tsgorilla_asan", "tsgorilla.dSYM", "tsgorilla_asan.dSYM", "tests/__pycache__", "__pycache__")); [shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink(missing_ok=True) for p in paths]'
