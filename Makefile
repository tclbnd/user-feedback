CXX ?= c++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: cholldl

cholldl: src/cholldl.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

cholldl_asan: src/cholldl.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: cholldl
	python3 -B tests/test_basic.py

asan: cholldl_asan
	python3 -B tests/test_asan.py

clean:
	rm -f cholldl cholldl_asan
	rm -rf cholldl.dSYM cholldl_asan.dSYM

.PHONY: all test asan clean
