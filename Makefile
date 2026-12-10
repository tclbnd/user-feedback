CXX := clang++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

all: tdigest

tdigest: src/tdigest.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

tdigest_asan: src/tdigest.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: tdigest
	python3 -B tests/test_basic.py

asan: tdigest_asan
	python3 -B tests/test_asan.py

clean:
	rm -rf tdigest tdigest_asan *.dSYM __pycache__ tests/__pycache__

.PHONY: all test asan clean
