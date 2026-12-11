CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan clean

all: ebpfver

ebpfver.o: src/ebpfver.cpp
	$(CXX) $(CXXFLAGS) -c -o $@ $<

ebpfver: ebpfver.o
	$(CXX) $(CXXFLAGS) -o $@ $<

ebpfver_asan.o: src/ebpfver.cpp
	$(CXX) $(ASANFLAGS) -c -o $@ $<

ebpfver_asan: ebpfver_asan.o
	$(CXX) $(ASANFLAGS) -o $@ $<

test: ebpfver
	python3 tests/test_basic.py

asan: ebpfver_asan
	python3 tests/test_asan.py

clean:
	rm -f ebpfver ebpfver_asan *.o
