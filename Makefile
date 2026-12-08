CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra -fPIC
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fPIC -fsanitize=address,undefined -fno-omit-frame-pointer

all: libquantstat.so

libquantstat.so: src/qkernel.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -shared -o $@ src/qkernel.c -lm

asan_bin: src/qkernel.c src/asan_driver.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/qkernel.c src/asan_driver.c -lm

test: all
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: asan_bin
	ASAN_OPTIONS=detect_leaks=0 ./asan_bin

bench: all
	python3 -B quantstat.py bench

clean:
	rm -f libquantstat.so asan_bin
	rm -rf asan_bin.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
