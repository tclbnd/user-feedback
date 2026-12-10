CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: http2frame

http2frame: src/http2frame.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

http2frame_asan: src/http2frame.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: http2frame
	python3 -B tests/test_basic.py

asan: http2frame_asan
	python3 -B tests/test_asan.py

clean:
	rm -f http2frame http2frame_asan *.o
