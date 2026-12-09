CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: ebpfchk

ebpfchk: src/ebpfchk.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/ebpfchk.c

ebpfchk_asan: src/ebpfchk.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/ebpfchk.c

test: ebpfchk
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: ebpfchk_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: ebpfchk
	./ebpfchk bench

clean:
	rm -f ebpfchk ebpfchk_asan .bench_tmp.ebpf
	rm -rf ebpfchk_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
