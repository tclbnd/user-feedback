CXX ?= c++
CPPFLAGS ?=
CXXFLAGS ?= -O3
LDFLAGS ?=
PYTHON ?= python3
WARN = -std=c++17 -Wall -Wextra -Wpedantic
SAN = -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all

.PHONY: all test asan clean
all: egraph

egraph: src/egraph.cpp
	$(CXX) $(CPPFLAGS) $(WARN) $(CXXFLAGS) $< $(LDFLAGS) -o $@

egraph_asan: src/egraph.cpp
	$(CXX) $(CPPFLAGS) $(WARN) -O1 -g $(SAN) $< $(LDFLAGS) -o $@

test: egraph
	$(PYTHON) -B tests/test_basic.py

asan: egraph_asan
	$(PYTHON) -B tests/test_asan.py

clean:
	rm -rf egraph egraph_asan egraph.dSYM egraph_asan.dSYM
