CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan fuzz clean

all: ssaprop

ssaprop: src/ssaprop.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

ssaprop_asan: src/ssaprop.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: ssaprop
	python3 tests/test_basic.py
	python3 tests/test_edge.py

asan: ssaprop_asan
	python3 tests/test_asan.py

fuzz: ssaprop
	python3 tests/fuzz.py 500

clean:
	rm -f ssaprop ssaprop_asan
	rm -rf ssaprop_asan.dSYM
