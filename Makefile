CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: rtreeknn

rtreeknn: src/rtreeknn.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

rtreeknn_asan: src/rtreeknn.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: rtreeknn
	python3 tests/test_basic.py

asan: rtreeknn_asan
	python3 tests/test_asan.py

clean:
	rm -f rtreeknn rtreeknn_asan *.o
