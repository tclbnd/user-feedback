CXX ?= c++
CXXFLAGS ?= -O3 -std=c++17 -Wall -Wextra -Wpedantic
PYTHON ?= python3
PROGRAM := admmqp
SOURCE := src/admmqp.cpp
SANITIZERS := -fsanitize=address,undefined -fno-sanitize-recover=all

.PHONY: all test asan clean
all: $(PROGRAM)

$(PROGRAM): $(SOURCE)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $< $(LDFLAGS) -o $@

test: $(PROGRAM)
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

$(PROGRAM)_asan: $(SOURCE)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -O1 -g -fno-omit-frame-pointer $(SANITIZERS) $< $(LDFLAGS) -o $@

asan: $(PROGRAM)_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -m unittest discover -s tests -p test_asan.py

clean:
	rm -rf $(PROGRAM) $(PROGRAM)_asan $(PROGRAM)_asan.dSYM
