CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: polybool

polybool: src/polybool.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

polybool_asan: src/polybool.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: polybool
	python3 -B tests/test_basic.py

asan: polybool_asan
	python3 -B tests/test_asan.py

clean:
	rm -f polybool polybool_asan *.o
