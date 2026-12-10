CXX ?= c++
CXXFLAGS ?= -O3 -std=c++17 -Wall -Wextra -Wpedantic -ffp-contract=off
SANFLAGS = -O1 -g -std=c++17 -Wall -Wextra -Wpedantic -ffp-contract=off -fsanitize=address,undefined -fno-omit-frame-pointer

.PHONY: all test bench asan clean
all: elasto2d

elasto2d: src/elasto2d.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $< $(LDFLAGS) $(LDLIBS) -o $@

elasto2d_asan: src/elasto2d.cpp
	$(CXX) $(CPPFLAGS) $(SANFLAGS) $< $(LDFLAGS) $(LDLIBS) -o $@

test: elasto2d
	python3 -B -m unittest discover -s tests -p test_basic.py

bench: elasto2d
	./elasto2d bench

asan: elasto2d_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

clean:
	rm -rf elasto2d elasto2d_asan elasto2d.dSYM elasto2d_asan.dSYM tests/__pycache__
