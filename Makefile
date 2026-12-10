CXX ?= c++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: fftconv

fftconv: src/fftconv.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

fftconv_asan: src/fftconv.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: fftconv
	python3 -B tests/test_basic.py

asan: fftconv_asan
	python3 -B tests/test_asan.py

clean:
	rm -f fftconv fftconv_asan
	rm -rf fftconv.dSYM fftconv_asan.dSYM

.PHONY: all test asan clean
