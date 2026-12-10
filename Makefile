CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: htbqos

htbqos: src/htbqos.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

htbqos_asan: src/htbqos.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: htbqos
	python3 -B tests/test_basic.py

asan: htbqos_asan
	python3 -B tests/test_asan.py

bench: htbqos
	./htbqos bench

clean:
	rm -f htbqos htbqos_asan
	rm -rf htbqos_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
