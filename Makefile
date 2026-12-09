CC ?= clang
export TMPDIR := $(CURDIR)/.tmp
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer

all: ziphard

ziphard: src/ziphard.c
	@mkdir -p $(TMPDIR)
	$(CC) $(CFLAGS) -o $@ src/ziphard.c

ziphard_asan: src/ziphard.c
	@mkdir -p $(TMPDIR)
	$(CC) $(ASAN_FLAGS) -o $@ src/ziphard.c

test: ziphard
	python3 -B -m unittest discover -s tests -p "test_basic.py"

asan: ziphard_asan
	ASAN_OPTIONS=detect_leaks=0 python3 -B -m unittest discover -s tests -p "test_asan.py"

bench: ziphard
	./ziphard bench

clean:
	rm -f ziphard ziphard_asan .bench_tmp.zph
	rm -rf ziphard_asan.dSYM $(TMPDIR)

.PHONY: all test asan bench clean
