CXX ?= c++
CXXFLAGS ?= -O3 -Wall -Wextra
SANFLAGS := -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer
LEAK_CHECK := $(if $(filter Darwin,$(shell uname -s)),0,1)

all: rstartree

rstartree: src/rstartree.cpp
	$(CXX) -std=c++17 $(CXXFLAGS) -o $@ $<

rstartree_asan: src/rstartree.cpp
	$(CXX) -std=c++17 $(SANFLAGS) -DRSTARTREE_CHECKS -o $@ $<

test: rstartree
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: rstartree_asan
	ASAN_OPTIONS=detect_leaks=$(LEAK_CHECK):halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

bench: rstartree
	./rstartree bench

clean:
	rm -f rstartree rstartree_asan
	rm -rf rstartree_asan.dSYM

.PHONY: all test asan bench clean
