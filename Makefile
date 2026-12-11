CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: edmonds

# Compile to an explicit object first so the build never depends on the
# compiler driver's temporary-object directory; then link the single object.
edmonds: src/edmonds.cpp
	$(CXX) $(CXXFLAGS) -c $< -o edmonds.o
	$(CXX) $(CXXFLAGS) -o $@ edmonds.o

edmonds_asan: src/edmonds.cpp
	$(CXX) $(ASANFLAGS) -c $< -o edmonds_asan.o
	$(CXX) $(ASANFLAGS) -o $@ edmonds_asan.o

test: edmonds
	python3 tests/test_basic.py

asan: edmonds_asan
	python3 tests/test_asan.py

clean:
	rm -f edmonds edmonds_asan edmonds.o edmonds_asan.o
	rm -rf edmonds_asan.dSYM
