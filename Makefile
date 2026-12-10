CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: eufsmt

eufsmt: src/eufsmt.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

eufsmt_asan: src/eufsmt.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: eufsmt
	python3 -B tests/test_basic.py

asan: eufsmt_asan
	python3 -B tests/test_asan.py

bench: eufsmt
	./eufsmt bench

clean:
	rm -f eufsmt eufsmt_asan
	rm -rf eufsmt_asan.dSYM .tmp __pycache__ tests/__pycache__

.PHONY: all test asan bench clean
