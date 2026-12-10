CXX := clang++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

# Route compiler/Python temporary files into the build tree so sandboxes with
# an unusable system TMPDIR can still build and run the test harness.
TMPDIR := $(CURDIR)/.tmp
export TMPDIR
$(shell mkdir -p $(TMPDIR))

all: s3fifo

s3fifo: src/s3fifo.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

s3fifo_asan: src/s3fifo.cpp
	$(CXX) $(ASAN_FLAGS) -o $@ $<

test: s3fifo
	python3 -B tests/test_basic.py

asan: s3fifo_asan
	python3 -B tests/test_asan.py

clean:
	rm -rf s3fifo s3fifo_asan *.dSYM __pycache__ tests/__pycache__

.PHONY: all test asan clean
