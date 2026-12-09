CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SANITIZERS = -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer

.PHONY: all test bench asan clean

all: rpcstream

rpcstream: src/rpcstream.c Makefile
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(LDFLAGS) -o $@ $< $(LDLIBS)

rpcstream_asan: src/rpcstream.c Makefile
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(SANITIZERS) $(LDFLAGS) -o $@ $< $(LDLIBS)

test: all
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

bench: all
	./rpcstream bench

asan: all rpcstream_asan
	$(PYTHON) -B -m unittest discover -s tests -p test_asan.py

clean:
	$(RM) rpcstream rpcstream_asan
	$(RM) -r rpcstream_asan.dSYM
