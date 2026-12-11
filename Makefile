CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: walengine

walengine: src/walengine.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

walengine_asan: src/walengine.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: walengine
	python3 tests/test_basic.py

asan: walengine_asan
	python3 tests/test_asan.py

clean:
	rm -f walengine walengine_asan
	rm -rf walengine_asan.dSYM
