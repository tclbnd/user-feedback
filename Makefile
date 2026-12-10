CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: ranscodec

ranscodec: src/ranscodec.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

ranscodec_asan: src/ranscodec.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: ranscodec
	python3 -B tests/test_basic.py

asan: ranscodec_asan
	python3 -B tests/test_asan.py

bench: ranscodec
	./ranscodec bench

clean:
	rm -f ranscodec ranscodec_asan
	rm -rf ranscodec_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
