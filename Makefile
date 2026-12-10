CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: diffpatch

diffpatch: src/diffpatch.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

diffpatch_asan: src/diffpatch.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: diffpatch
	python3 -B tests/test_basic.py

asan: diffpatch_asan
	python3 -B tests/test_asan.py

clean:
	rm -f diffpatch diffpatch_asan *.o
