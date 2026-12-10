CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: crdttext

crdttext: src/crdttext.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

crdttext_asan: src/crdttext.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: crdttext
	python3 -B tests/test_basic.py

asan: crdttext_asan
	python3 -B tests/test_asan.py

clean:
	rm -f crdttext crdttext_asan *.o
