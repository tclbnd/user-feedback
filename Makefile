CC ?= cc
PYTHON ?= python3
CFLAGS ?= -O3
CSTD := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
BUILD := build

ifeq ($(shell uname -s),Darwin)
LIB := libwass.dylib
LIB_FLAGS := -dynamiclib
LEAKS := 0
else
LIB := libwass.so
LIB_FLAGS := -shared
LEAKS := 1
endif

all: $(LIB)

# 先在工作区内生成对象文件再链接，避免向不可写的系统临时目录写中间产物。
$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/wass.o: src/wass.c src/wass.h | $(BUILD)
	$(CC) $(CSTD) $(CFLAGS) -fPIC -c src/wass.c -o $@

$(LIB): $(BUILD)/wass.o
	$(CC) $(LIB_FLAGS) -o $@ $(BUILD)/wass.o -lm

$(BUILD)/wass_san.o: src/wass.c src/wass.h | $(BUILD)
	$(CC) $(CSTD) $(SAN) -c src/wass.c -o $@

$(BUILD)/asan_driver.o: tests/asan_driver.c src/wass.h | $(BUILD)
	$(CC) $(CSTD) $(SAN) -c tests/asan_driver.c -o $@

native_asan: $(BUILD)/wass_san.o $(BUILD)/asan_driver.o
	$(CC) $(SAN) -o $@ $(BUILD)/wass_san.o $(BUILD)/asan_driver.o -lm

asan: native_asan
	ASAN_OPTIONS=detect_leaks=$(LEAKS):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./native_asan

test: all
	WASS_TEST_TMP=$(CURDIR)/$(BUILD) $(PYTHON) -B -m unittest discover -s tests

bench: all
	@d=$(CURDIR)/$(BUILD)/bench && mkdir -p $$d && \
		$(PYTHON) -B wassstat.py gen "$$d/observations.bin" --rows 500000 && \
		$(PYTHON) -B wassstat.py bench "$$d/observations.bin"

clean:
	rm -f $(LIB) native_asan
	rm -rf native_asan.dSYM $(BUILD)

.PHONY: all test asan bench clean
