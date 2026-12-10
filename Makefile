CXX := clang++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: linkcut

linkcut: src/linkcut.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

linkcut_asan: src/linkcut.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: linkcut
	python3 -B tests/test_basic.py

asan: linkcut_asan
	python3 -B tests/test_asan.py

clean:
	rm -rf linkcut linkcut_asan *.dSYM __pycache__ tests/__pycache__ .demo_*.ops

.PHONY: all test asan clean
