CXXFLAGS ?= -O3 -Wall -Wextra -Wpedantic
SANFLAGS = -O1 -g -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer

.PHONY: all test asan bench clean
all: polyclip

polyclip: src/polyclip.cpp
	$(CXX) -std=c++17 $(CXXFLAGS) $(LDFLAGS) $< -o $@

polyclip_asan: src/polyclip.cpp
	$(CXX) -std=c++17 $(SANFLAGS) $(LDFLAGS) $< -o $@

test: polyclip
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: polyclip_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

bench: polyclip
	./polyclip bench

clean:
	rm -f polyclip polyclip_asan
	rm -rf polyclip.dSYM polyclip_asan.dSYM tests/__pycache__
