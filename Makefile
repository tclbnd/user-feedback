CXX ?= c++
PYTHON ?= python3
CXXFLAGS ?= -O3
WARNINGS = -std=c++17 -Wall -Wextra -Wpedantic
SANITIZERS = -fsanitize=address,undefined -fno-sanitize-recover=all

.PHONY: all test asan clean
all: chandysnap

chandysnap: src/chandysnap.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(WARNINGS) $< $(LDFLAGS) -o $@

chandysnap-asan: src/chandysnap.cpp
	$(CXX) $(CPPFLAGS) -O1 -g $(WARNINGS) $(SANITIZERS) -fno-omit-frame-pointer $< $(LDFLAGS) -o $@

test: chandysnap
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py -v

asan: chandysnap-asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -m unittest discover -s tests -p test_asan.py -v

clean:
	rm -f chandysnap chandysnap-asan
	rm -rf chandysnap.dSYM chandysnap-asan.dSYM
