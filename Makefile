CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: quiccong

quiccong: src/quiccong.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

quiccong_asan: src/quiccong.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: quiccong
	python3 tests/test_basic.py

asan: quiccong_asan
	python3 tests/test_asan.py

clean:
	rm -f quiccong quiccong_asan
	rm -rf quiccong_asan.dSYM
