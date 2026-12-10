CXX ?= c++
CXXFLAGS ?= -O3
PYTHON ?= python3

.PHONY: all test asan bench clean

all: rcspgraph

rcspgraph: src/rcspgraph.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++17 -Wall -Wextra -Wpedantic $< $(LDFLAGS) -o $@

rcspgraph_asan: src/rcspgraph.cpp
	$(CXX) $(CPPFLAGS) -std=c++17 -g -O1 -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer $< $(LDFLAGS) -o $@

test: rcspgraph
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

asan: rcspgraph_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -m unittest discover -s tests -p test_asan.py

bench: rcspgraph
	./rcspgraph bench

clean:
	rm -f rcspgraph rcspgraph_asan
	find . -type d \( -name '*.dSYM' -o -name '__pycache__' \) -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
