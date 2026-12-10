CC ?= clang
CSTD := -std=c11
WARN := -Wall -Wextra
OPT := -O3
# Keep floating-point operation order aligned with the Python reference
# (separate multiply/add rounding) and avoid contraction surprises.
FPCONTRACT := -ffp-contract=off
SAN := -fsanitize=address,undefined -fno-omit-frame-pointer
PY := python3 -B
LIB := libdriftcore.dylib
ASAN_BIN := driftcore_asan
BUILD := build
CORE_SRC := src/driftcore.c
CORE_HDR := src/driftcore.h
ASAN_SRC := tools/asan_main.c

CFLAGS := $(CSTD) $(OPT) $(WARN) $(FPCONTRACT) -fPIC

.PHONY: all asan test bench clean

all: $(LIB)

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/driftcore.o: $(CORE_SRC) $(CORE_HDR) | $(BUILD)
	$(CC) $(CFLAGS) -c $(CORE_SRC) -o $@

$(LIB): $(BUILD)/driftcore.o
	$(CC) -shared -o $@ $< -lm

$(BUILD)/driftcore_asan.o: $(CORE_SRC) $(CORE_HDR) | $(BUILD)
	$(CC) $(CSTD) -O1 -g $(WARN) $(FPCONTRACT) $(SAN) -c $(CORE_SRC) -o $@

$(BUILD)/asan_main.o: $(ASAN_SRC) $(CORE_HDR) | $(BUILD)
	$(CC) $(CSTD) -O1 -g $(WARN) $(FPCONTRACT) $(SAN) -c $(ASAN_SRC) -o $@

asan: $(ASAN_BIN)
	ASAN_OPTIONS=detect_leaks=0 ./$(ASAN_BIN)

$(ASAN_BIN): $(BUILD)/driftcore_asan.o $(BUILD)/asan_main.o
	$(CC) $(SAN) -o $@ $^ -lm

test: all
	mkdir -p .tmp
	TMPDIR=$(CURDIR)/.tmp $(PY) -m unittest discover -s tests

bench: all
	$(PY) driftstat.py bench --rows 400000

clean:
	rm -f $(LIB) driftcore.o asan_main.o $(ASAN_BIN) bench_ref.bin bench_cur.bin
	rm -rf $(BUILD) .tmp driftcore_asan.dSYM
