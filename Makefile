CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: deflatez

deflatez: src/deflatez.cpp
	$(CXX) $(CXXFLAGS) -c $< -o deflatez.o
	$(CXX) deflatez.o -o $@

deflatez_asan: src/deflatez.cpp
	$(CXX) $(ASANFLAGS) -c $< -o deflatez_asan.o
	$(CXX) $(ASANFLAGS) deflatez_asan.o -o $@

test: deflatez
	python3 tests/test_basic.py

asan: deflatez_asan
	python3 tests/test_asan.py

clean:
	rm -f deflatez deflatez_asan *.o
