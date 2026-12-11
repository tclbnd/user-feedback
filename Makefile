CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: wasminterp

wasminterp.o: src/wasminterp.cpp
	$(CXX) $(CXXFLAGS) -c -o $@ $<

wasminterp: wasminterp.o
	$(CXX) -o $@ $<

wasminterp_asan.o: src/wasminterp.cpp
	$(CXX) $(ASANFLAGS) -c -o $@ $<

wasminterp_asan: wasminterp_asan.o
	$(CXX) -fsanitize=address,undefined -o $@ $<

test: wasminterp
	python3 tests/test_basic.py

asan: wasminterp_asan
	python3 tests/test_asan.py

clean:
	rm -f wasminterp wasminterp_asan wasminterp.o wasminterp_asan.o *.o
