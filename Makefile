CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SANITIZERS = -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
SOURCES = src/grpcwire.c src/wire.c src/text.c

export TMPDIR := $(CURDIR)/.tmp

.PHONY: all test bench asan clean

all: grpcwire

grpcwire: $(SOURCES) src/grpcwire.h Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

grpcwire_asan: $(SOURCES) src/grpcwire.h Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(SANITIZERS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

test: all
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

bench: all
	@mkdir -p $(TMPDIR)
	$(PYTHON) -B tests/replay.py

asan: all grpcwire_asan
	$(PYTHON) -B -m unittest discover -s tests -p test_asan.py

clean:
	$(RM) grpcwire grpcwire_asan
	$(RM) -r grpcwire_asan.dSYM .tmp
