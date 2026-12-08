CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SANITIZERS = -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
export TMPDIR := $(CURDIR)/.tmp

.PHONY: all test bench asan clean

all: ndmcp

ndmcp: src/ndmcp.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(LDFLAGS) -o $@ $< $(LDLIBS)

ndmcp_asan: src/ndmcp.c Makefile
	@mkdir -p $(TMPDIR)
	$(CC) $(CPPFLAGS) $(WARNINGS) $(CFLAGS) $(SANITIZERS) $(LDFLAGS) -o $@ $< $(LDLIBS)

test: all
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

bench: all
	@mkdir -p $(TMPDIR)
	$(PYTHON) -B tests/replay.py

asan: all ndmcp_asan
	$(PYTHON) -B -m unittest discover -s tests -p test_asan.py

clean:
	$(RM) ndmcp ndmcp_asan
	$(RM) -r ndmcp.dSYM ndmcp_asan.dSYM .tmp
