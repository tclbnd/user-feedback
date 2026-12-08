CC := clang
CFLAGS := -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer

.PHONY: all asan test bench clean

all: colframe

colframe: colframe.c
	$(CC) $(CFLAGS) colframe.c -o colframe

asan: colframe_asan

colframe_asan: colframe.c
	$(CC) $(ASAN_FLAGS) colframe.c -o colframe_asan

test: colframe
	python3 -B tests/test_basic.py
	python3 -B tests/test_errcodes.py
	python3 -B tests/test_fuzz.py
	python3 -B tests/test_roundtrip.py

bench: colframe
	./colframe bench 16

clean:
	rm -f colframe colframe_asan
