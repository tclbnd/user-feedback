CXX ?= c++
PYTHON ?= python3
CXXFLAGS ?= -O3
COMMON = -std=c++17 -Wall -Wextra -Wpedantic -pthread
SAN = -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all
SOURCES = src/main.cpp src/store.hpp src/format.hpp
export TMPDIR := $(CURDIR)/.tmp

.PHONY: all test asan bench clean
all: seglog

seglog: $(SOURCES) Makefile
	@mkdir -p "$(TMPDIR)"
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(COMMON) $(LDFLAGS) -o $@ $< $(LDLIBS)

seglog_asan: $(SOURCES) Makefile
	@mkdir -p "$(TMPDIR)"
	$(CXX) $(CPPFLAGS) $(COMMON) $(SAN) $(LDFLAGS) -o $@ $< $(LDLIBS)

test: seglog
	@mkdir -p "$(TMPDIR)"
	$(PYTHON) -B -m unittest discover -s tests

asan: seglog_asan
	@mkdir -p "$(TMPDIR)"
	SEGLOG_BIN=./seglog_asan ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -m unittest discover -s tests

bench: seglog
	@mkdir -p "$(TMPDIR)"
	$(PYTHON) -B -c 'import subprocess,tempfile; d=tempfile.TemporaryDirectory(); subprocess.run(["./seglog","bench",d.name],check=True)'

clean:
	$(RM) seglog seglog_asan
	$(RM) -r seglog_asan.dSYM .tmp
