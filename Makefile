CXX := c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: pdesolver

pdesolver: src/pdesolver.cpp
	$(CXX) $(CXXFLAGS) -o pdesolver src/pdesolver.cpp

test: all
	python3 tests/test_basic.py

asan:
	$(CXX) $(ASAN_FLAGS) -o pdesolver_asan src/pdesolver.cpp
	python3 tests/test_asan.py

clean:
	rm -f pdesolver pdesolver_asan
