CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: colscan

colscan: src/colscan.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

colscan_asan: src/colscan.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: colscan
	python3 -B tests/test_basic.py

asan: colscan_asan
	python3 -B tests/test_asan.py

clean:
	rm -f colscan colscan_asan *.o
