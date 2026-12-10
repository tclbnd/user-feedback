CXX ?= c++
PYTHON ?= python3
CXXFLAGS ?= -O3
COMMON = -std=c++17 -Wall -Wextra -Wpedantic -pthread
SANITIZE = -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer

.PHONY: all test asan clean
all: chaselev

chaselev: src/chaselev.cpp
	$(CXX) $(CPPFLAGS) $(COMMON) $(CXXFLAGS) $< $(LDFLAGS) -o $@

chaselev-asan: src/chaselev.cpp
	$(CXX) $(CPPFLAGS) $(COMMON) $(SANITIZE) $< $(LDFLAGS) -o $@

test: chaselev
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py -v

asan: chaselev-asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B tests/test_asan.py

clean:
	$(RM) -r chaselev chaselev-asan chaselev.dSYM chaselev-asan.dSYM
