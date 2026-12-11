# cxxwrap.sh is a thin pass-through to c++ that only redirects TMPDIR when the
# inherited temp directory is unusable (restricted sandboxes). In a normal
# environment it behaves exactly like invoking c++ directly.
override CXX := $(CURDIR)/cxxwrap.sh
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: raftsim

raftsim: src/raftsim.cpp cxxwrap.sh
	$(CXX) $(CXXFLAGS) -o $@ $<

raftsim_asan: src/raftsim.cpp cxxwrap.sh
	$(CXX) $(ASANFLAGS) -o $@ $<

# pywrap.sh mirrors cxxwrap.sh for the Python harness's temp directories.
test: raftsim
	./pywrap.sh tests/test_basic.py

asan: raftsim_asan
	./pywrap.sh tests/test_asan.py

clean:
	rm -rf raftsim raftsim_asan *.o *.dSYM
