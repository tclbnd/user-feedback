CXX ?= c++
PYTHON ?= python3
CXXFLAGS ?= -O3
COMMON = -std=c++17 -Wall -Wextra -Wpedantic
SANITIZE = -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer

.PHONY: all test asan clean
all: saislcp

saislcp: src/saislcp.cpp
	$(CXX) $(CPPFLAGS) $(COMMON) $(CXXFLAGS) $< $(LDFLAGS) -o $@

saislcp-asan: src/saislcp.cpp
	$(CXX) $(CPPFLAGS) $(COMMON) $(SANITIZE) $< $(LDFLAGS) -o $@

test: saislcp
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py -v

asan: saislcp-asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B tests/test_asan.py

clean:
	$(RM) -r saislcp saislcp-asan saislcp.dSYM saislcp-asan.dSYM
