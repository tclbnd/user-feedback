CXX ?= c++
CXXFLAGS ?= -O3
WARNINGS = -std=c++17 -Wall -Wextra -Wpedantic
SOURCE = src/crdtsync.cpp

.PHONY: all test bench asan clean
all: crdtsync

crdtsync: $(SOURCE)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(WARNINGS) $< $(LDFLAGS) -o $@

crdtsync_asan: $(SOURCE)
	$(CXX) $(CPPFLAGS) -O1 -g $(WARNINGS) -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer $< $(LDFLAGS) -o $@

test: crdtsync
	python3 -B -m unittest discover -s tests -p test_basic.py

bench: crdtsync
	./crdtsync bench

asan: crdtsync_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

clean:
	rm -rf crdtsync crdtsync_asan crdtsync.dSYM crdtsync_asan.dSYM .demo.ops __pycache__ tests/__pycache__
