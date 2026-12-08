CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: netpcap

netpcap: src/netpcap.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/netpcap.c

netpcap_asan: src/netpcap.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/netpcap.c

test: netpcap
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: netpcap_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: netpcap
	./netpcap bench

clean:
	rm -f netpcap netpcap_asan bench_tmp.pcx
	rm -rf netpcap_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
