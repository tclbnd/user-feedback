CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: ranscodec

ranscodec.o: src/ranscodec.cpp
	$(CXX) $(CXXFLAGS) -c $< -o $@

ranscodec: ranscodec.o
	$(CXX) $(CXXFLAGS) $< -o $@

ranscodec_asan.o: src/ranscodec.cpp
	$(CXX) $(ASANFLAGS) -c $< -o $@

ranscodec_asan: ranscodec_asan.o
	$(CXX) $(ASANFLAGS) $< -o $@

test: ranscodec
	mkdir -p .tmp
	TMPDIR=$(CURDIR)/.tmp python3 -B tests/test_basic.py
	TMPDIR=$(CURDIR)/.tmp python3 -B tests/test_engine.py

asan: ranscodec_asan
	mkdir -p .tmp
	TMPDIR=$(CURDIR)/.tmp python3 -B tests/test_asan.py
	TMPDIR=$(CURDIR)/.tmp RANS_BIN=$(CURDIR)/ranscodec_asan python3 -B tests/test_engine.py

bench: ranscodec
	./ranscodec bench

clean:
	rm -f ranscodec ranscodec_asan ranscodec.o ranscodec_asan.o
	rm -f src/ranscodec_v2.cpp ranscodec_v2.o ranscodec_v2_asan.o
	rm -f ranscodec_new ranscodec_new_asan
	rm -rf ranscodec_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
