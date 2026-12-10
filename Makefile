CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: raftsim

raftsim: src/raftsim.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

raftsim_asan: src/raftsim.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: raftsim
	python3 -B tests/test_basic.py

asan: raftsim_asan
	python3 -B tests/test_asan.py

clean:
	rm -f raftsim raftsim_asan *.o
