CXX ?= c++
CXXFLAGS := -std=c++17 -O2 -pipe -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -pipe -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: quiccong

quiccong: src/quiccong.cpp
	$(CXX) $(CXXFLAGS) -c src/quiccong.cpp -o quiccong.o
	$(CXX) -pipe -o quiccong quiccong.o

quiccong_asan: src/quiccong.cpp
	$(CXX) $(ASAN_FLAGS) -c src/quiccong.cpp -o quiccong_asan.o
	$(CXX) -pipe -fsanitize=address,undefined -o quiccong_asan quiccong_asan.o

test: quiccong
	python3 tests/test_basic.py

asan: quiccong_asan
	python3 tests/test_asan.py

clean:
	rm -f quiccong quiccong_asan quiccong.o quiccong_asan.o
	rm -rf quiccong_asan.dSYM
