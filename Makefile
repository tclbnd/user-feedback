CXX ?= c++
CXXFLAGS ?= -O3
WARNINGS = -Wall -Wextra -Wpedantic
SOURCE = src/earley.cpp

.PHONY: all test asan clean
all: earley

earley: $(SOURCE)
	$(CXX) -std=c++17 $(CXXFLAGS) $(WARNINGS) $(SOURCE) -o $@

earley-asan: $(SOURCE)
	$(CXX) -std=c++17 -O1 -g $(WARNINGS) -fno-omit-frame-pointer -fno-sanitize-recover=all -fsanitize=address,undefined $(SOURCE) -o $@

test: earley
	python3 -B -m unittest discover -s tests -p test_basic.py -v

asan: earley-asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py -v

clean:
	rm -rf earley earley-asan earley.dSYM earley-asan.dSYM __pycache__ tests/__pycache__
