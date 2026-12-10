CXX ?= c++
CXXFLAGS ?= -O3
PYTHON ?= python3
WARNINGS = -std=c++17 -Wall -Wextra -Wpedantic -ffp-contract=off
SANITIZE = -fsanitize=address,undefined,float-divide-by-zero -fno-sanitize-recover=all -fno-omit-frame-pointer

.PHONY: all test asan bench clean
all: swe2d

swe2d.o: src/swe2d.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(WARNINGS) -c $< -o $@

swe2d: swe2d.o
	$(CXX) $(CXXFLAGS) $(WARNINGS) $< $(LDFLAGS) -o $@

swe2d_asan.o: src/swe2d.cpp
	$(CXX) $(CPPFLAGS) -O1 -g $(WARNINGS) $(SANITIZE) -c $< -o $@

swe2d_asan: swe2d_asan.o
	$(CXX) $(SANITIZE) $< $(LDFLAGS) -o $@

test: swe2d
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

asan: swe2d_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -m unittest discover -s tests -p test_asan.py

bench: swe2d
	./swe2d bench

clean:
	rm -f swe2d swe2d_asan swe2d.o swe2d_asan.o
	find . -type d \( -name '*.dSYM' -o -name '__pycache__' \) -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
