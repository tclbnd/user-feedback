CXX ?= c++
CXXFLAGS ?= -O3
COMMON = -std=c++17 -Wall -Wextra -Wpedantic -pthread

.PHONY: all test asan bench clean

all: artree

artree: src/artree.cpp Makefile
	$(CXX) $(CPPFLAGS) $(COMMON) $(CXXFLAGS) $< $(LDFLAGS) -o $@

artree_asan: src/artree.cpp Makefile
	$(CXX) $(CPPFLAGS) $(COMMON) -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all $< $(LDFLAGS) -o $@

test: artree
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: artree_asan
	python3 -B -m unittest discover -s tests -p test_asan.py

bench: artree
	./artree bench

clean:
	rm -rf artree artree_asan artree_asan.dSYM .demo.case tests/__pycache__
