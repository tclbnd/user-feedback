CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SANITIZERS = -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all
SOURCES = src/main.c src/replay.c src/transport.c src/multipart.c src/syntax.c
HEADERS = src/mpstream.h src/multipart.h src/syntax.h
export TMPDIR := $(CURDIR)/.tmp

.PHONY: all test asan bench clean
all: mpstream

mpstream: $(SOURCES) $(HEADERS) Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

mpstream_asan: $(SOURCES) $(HEADERS) Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(SANITIZERS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

test: all
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

asan: all mpstream_asan
	$(PYTHON) -B -m unittest discover -s tests -p test_asan.py

bench: all
	./mpstream bench

clean:
	$(RM) mpstream mpstream_asan
	$(RM) -r .tmp mpstream_asan.dSYM
