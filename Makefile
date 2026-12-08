CC ?= clang
CSTD := -std=c11
WARN := -Wall -Wextra
LIB := libstatcore.dylib
PY := python3 -B
BUILD := .build
TMPDIR := $(CURDIR)/.tmp
export TMPDIR

.PHONY: all test bench asan clean

all: $(LIB)

$(BUILD):
	mkdir -p $@ $(TMPDIR)

$(BUILD)/statcore.o: src/statcore.c src/statcore.h | $(BUILD)
	$(CC) $(CSTD) -O3 $(WARN) -fPIC -c -o $@ src/statcore.c

$(LIB): $(BUILD)/statcore.o
	$(CC) -shared -o $@ $< -lm

$(BUILD)/statcore_asan.o: src/statcore.c src/statcore.h | $(BUILD)
	$(CC) $(CSTD) -O1 -g $(WARN) -fsanitize=address,undefined \
		-fno-omit-frame-pointer -fPIC -c -o $@ src/statcore.c

$(BUILD)/asan_main.o: tools/asan_main.c src/statcore.h | $(BUILD)
	$(CC) $(CSTD) -O1 -g $(WARN) -fsanitize=address,undefined \
		-fno-omit-frame-pointer -I src -c -o $@ tools/asan_main.c

asan: $(BUILD)/statcore_asan.o $(BUILD)/asan_main.o
	$(CC) -fsanitize=address,undefined -o statcore_asan $^ -lm
	ASAN_OPTIONS=detect_leaks=0 ./statcore_asan

test: all
	$(PY) -m unittest discover -s tests

bench: all
	$(PY) stataudit.py bench --rows 500000

clean:
	rm -f $(LIB) statcore_asan bench_stream.bin asan_stream.bin
	rm -rf statcore_asan.dSYM $(BUILD) $(TMPDIR)
