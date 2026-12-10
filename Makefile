CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS = -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

# Keep compiler/linker temporaries inside the workspace.
TMPDIR := $(CURDIR)/.tmp
export TMPDIR
$(shell mkdir -p $(TMPDIR))

.PHONY: all test asan fuzz clean

all: crdttext

crdttext: src/crdttext.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

crdttext_asan: src/crdttext.cpp
	$(CXX) $(ASANFLAGS) -o $@ $<

crdttext_selfcheck: src/crdttext.cpp
	$(CXX) $(ASANFLAGS) -DCRDT_SELFCHECK -o $@ $<

test: crdttext
	python3 -B tests/test_basic.py
	python3 -B tests/fuzz_gen.py

asan: crdttext_asan
	python3 -B tests/test_asan.py

fuzz: crdttext
	python3 -B tests/fuzz_gen.py 200

fuzz-asan: crdttext_asan
	CRDT_BIN=$(CURDIR)/crdttext_asan python3 -B tests/fuzz_gen.py 40

clean:
	rm -f crdttext crdttext_asan crdttext_selfcheck *.o
