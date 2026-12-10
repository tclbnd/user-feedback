CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: tsgorilla

tsgorilla: src/tsgorilla.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

tsgorilla_asan: src/tsgorilla.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: tsgorilla
	python3 tests/test_basic.py

asan: tsgorilla_asan
	python3 tests/test_asan.py

clean:
	rm -f tsgorilla tsgorilla_asan *.o
