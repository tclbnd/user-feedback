CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic -Werror
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer \
	-Wall -Wextra -Wpedantic -Werror

.PHONY: all test asan clean

all: vlgparse

vlgparse: src/vlgparse.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

vlgparse_asan: src/vlgparse.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: vlgparse
	python3 tests/test_basic.py

asan: vlgparse_asan
	python3 tests/test_asan.py

clean:
	rm -f vlgparse vlgparse_asan
	rm -rf vlgparse_asan.dSYM
