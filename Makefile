CXX ?= c++
COMMON := -std=c++17 -Wall -Wextra -Wpedantic
CXXFLAGS ?= -O3

.PHONY: all test asan bench clean

all: regalloc

regalloc: src/regalloc.cpp
	$(CXX) $(CPPFLAGS) $(COMMON) $(CXXFLAGS) $< $(LDFLAGS) -o $@

regalloc_asan: src/regalloc.cpp
	$(CXX) $(CPPFLAGS) $(COMMON) -O1 -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all $< $(LDFLAGS) -o $@

test: regalloc
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: regalloc_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

bench: regalloc
	./regalloc bench

clean:
	rm -rf regalloc regalloc_asan regalloc.dSYM regalloc_asan.dSYM tests/__pycache__ __pycache__
