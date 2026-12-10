CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
CSTD := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
BUILD := build

ifeq ($(shell uname -s),Darwin)
LIB := librankcorr.dylib
LIB_FLAGS := -dynamiclib
LEAKS := 0
else
LIB := librankcorr.so
LIB_FLAGS := -shared
LEAKS := 1
endif

all: $(LIB)

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/rankcorr.o: src/rankcorr.c src/rankcorr.h | $(BUILD)
	$(CC) $(CSTD) $(CFLAGS) -fPIC -c src/rankcorr.c -o $@

$(LIB): $(BUILD)/rankcorr.o
	$(CC) $(CSTD) $(CFLAGS) $(LIB_FLAGS) -fPIC -o $@ $(BUILD)/rankcorr.o -lm

native_asan: $(BUILD)/asan_rankcorr.o $(BUILD)/asan_driver.o
	$(CC) $(CSTD) $(SAN) -o $@ $(BUILD)/asan_rankcorr.o $(BUILD)/asan_driver.o -lm

$(BUILD)/asan_rankcorr.o: src/rankcorr.c src/rankcorr.h | $(BUILD)
	$(CC) $(CSTD) $(SAN) -c src/rankcorr.c -o $@

$(BUILD)/asan_driver.o: tests/asan_driver.c src/rankcorr.h | $(BUILD)
	$(CC) $(CSTD) $(SAN) -c tests/asan_driver.c -o $@

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	$(PYTHON) -B -m unittest discover -s tests

bench: all
	@d=$$(mktemp -d); trap 'rm -rf "$$d"' EXIT; \
		$(PYTHON) -B rankcorr.py gen "$$d/readings.bin" --rows 500000 && \
		$(PYTHON) -B rankcorr.py bench "$$d/readings.bin"

clean:
	rm -f $(LIB) native_asan
	rm -rf $(BUILD) native_asan.dSYM

.PHONY: all test asan bench clean
