CC = clang
TMPDIR := /private/tmp/zq-single-pilot-e5rea3de/N04/tmp
export TMPDIR
CFLAGS = -std=c11 -O3 -Wall -Wextra
ASAN_FLAGS = -std=c11 -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra
SRC = src/tcstream.c src/main.c
HDR = src/tcstream.h

.PHONY: all asan test test_asan bench clean

all: streamtc streamgen

streamtc: $(SRC) $(HDR)
	$(CC) $(CFLAGS) -o $@ $(SRC)

streamgen: tools/streamgen.c
	$(CC) $(CFLAGS) -o $@ $<

asan: streamtc_asan

streamtc_asan: $(SRC) $(HDR)
	$(CC) $(ASAN_FLAGS) -o $@ $(SRC)

test_tcstream: tests/test_tcstream.c src/tcstream.c $(HDR)
	$(CC) $(CFLAGS) -Isrc -o $@ tests/test_tcstream.c src/tcstream.c

test: test_tcstream streamtc
	./test_tcstream

test_asan:
	$(CC) $(ASAN_FLAGS) -Isrc -o test_asan tests/test_tcstream.c src/tcstream.c
	./test_asan

bench: streamtc streamgen
	./streamgen 32 > bench.in
	./streamtc --chunk-spec rand:7:1024 --stats bench.in > /dev/null; status=$$?; rm -f bench.in; exit $$status

clean:
	rm -rf streamtc streamgen streamtc_asan test_tcstream test_asan *.dSYM bench.in bench.out bench.log
