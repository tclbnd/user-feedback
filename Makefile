CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

# Keep compiler/linker temporaries inside the workspace: some sandboxed
# environments make the inherited TMPDIR unusable.
BUILD_TMP := $(CURDIR)/.build-tmp
export TMPDIR := $(BUILD_TMP)

.PHONY: all test asan clean

all: rtreeknn

rtreeknn: src/rtreeknn.cpp
	mkdir -p $(BUILD_TMP)
	$(CXX) $(CXXFLAGS) -o $@ $<

rtreeknn_asan: src/rtreeknn.cpp
	mkdir -p $(BUILD_TMP)
	$(CXX) $(ASANFLAGS) -o $@ $<

test: rtreeknn
	python3 tests/test_basic.py

asan: rtreeknn_asan
	python3 tests/test_asan.py

clean:
	rm -f rtreeknn rtreeknn_asan *.o
	rm -rf rtreeknn_asan.dSYM
	rm -rf $(BUILD_TMP)
