CXX ?= c++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Werror
ASANFLAGS ?= -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

# Keep compiler/python temporary files inside the workspace so builds and
# tests also work under sandboxes with a restricted system temp directory.
TMPDIR := $(CURDIR)/.tmp
export TMPDIR

all: cholldl

.tmp:
	mkdir -p $@

cholldl: src/cholldl.cpp | .tmp
	$(CXX) $(CXXFLAGS) -o $@ $<

cholldl_asan: src/cholldl.cpp | .tmp
	$(CXX) $(ASANFLAGS) -o $@ $<

test: cholldl | .tmp
	python3 -B tests/test_basic.py

asan: cholldl_asan | .tmp
	python3 -B tests/test_asan.py

clean:
	rm -f cholldl cholldl_asan
	rm -rf cholldl.dSYM cholldl_asan.dSYM
	rm -rf .tmp

.PHONY: all test asan clean
