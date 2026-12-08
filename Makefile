CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SANITIZERS = -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all
SOURCES = src/respstream.c src/stream.c src/syntax.c
HEADERS = src/stream.h src/syntax.h
export TMPDIR := $(CURDIR)/.tmp

.PHONY: all test bench asan clean
all: respstream

respstream: $(SOURCES) $(HEADERS) Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

respstream_asan: $(SOURCES) $(HEADERS) Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(SANITIZERS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

test: all
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

asan: all respstream_asan
	$(PYTHON) -B -m unittest discover -s tests -p test_asan.py

bench: all
	./respstream bench

clean:
	$(RM) respstream respstream_asan
	$(RM) -r .tmp respstream_asan.dSYM
