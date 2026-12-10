CXX ?= g++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all bench asan clean test

all: lseqdoc

lseqdoc: src/lseqdoc.cpp
	$(CXX) $(CXXFLAGS) -o lseqdoc src/lseqdoc.cpp

bench: lseqdoc
	./lseqdoc bench

asan: src/lseqdoc.cpp
	$(CXX) $(ASANFLAGS) -o lseqdoc_asan src/lseqdoc.cpp
	LSEQDOC_BIN=./lseqdoc_asan python3 -B -m unittest discover -s tests -p 'test_*.py'
	rm -f lseqdoc_asan

test: lseqdoc
	python3 -B -m unittest discover -s tests -p 'test_*.py'

clean:
	rm -f lseqdoc lseqdoc_asan
