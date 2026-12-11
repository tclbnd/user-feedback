CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: hpackmux

hpackmux: src/hpackmux.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

hpackmux_asan: src/hpackmux.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: hpackmux
	python3 tests/test_basic.py

asan: hpackmux_asan
	python3 tests/test_asan.py

clean:
	rm -f hpackmux hpackmux_asan
	rm -rf hpackmux_asan.dSYM
