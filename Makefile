CXX ?= c++
PYTHON ?= python3
export TMPDIR := $(CURDIR)/.tmp
COMMON := -std=c++17 -Wall -Wextra -Wpedantic -pthread
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all
SOURCES := src/main.cpp src/store.hpp src/wal.hpp src/workload.hpp

all: btreelog

btreelog: $(SOURCES) Makefile
	@mkdir -p "$(TMPDIR)"
	$(CXX) $(COMMON) -O3 -o $@ $<

btreelog_asan: $(SOURCES) Makefile
	@mkdir -p "$(TMPDIR)"
	$(CXX) $(COMMON) $(SAN) -o $@ $<

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	$(PYTHON) -B -c 'import subprocess,tempfile; d=tempfile.TemporaryDirectory(); subprocess.run(["./btreelog","bench",d.name],check=True)'

asan: btreelog_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 BTREELOG_BIN=./btreelog_asan $(PYTHON) -B -m unittest discover -s tests
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -c 'import subprocess,tempfile; d=tempfile.TemporaryDirectory(); subprocess.run(["./btreelog_asan","lifetime",d.name],check=True)'
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -c 'import subprocess,tempfile; d=tempfile.TemporaryDirectory(); subprocess.run(["./btreelog_asan","stress",d.name],check=True)'
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -c 'import subprocess,tempfile; d=tempfile.TemporaryDirectory(); subprocess.run(["./btreelog_asan","overlap",d.name],check=True)'

clean:
	$(RM) btreelog btreelog_asan
	$(RM) -r btreelog_asan.dSYM .tmp

.PHONY: all test bench asan clean
