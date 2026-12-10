CXX ?= c++
CXXFLAGS ?= -O3
COMMON = -std=c++17 -Wall -Wextra -Wpedantic

.PHONY: all bench test asan clean
all: kademlia

kademlia: src/kademlia.cpp
	$(CXX) $(COMMON) $(CXXFLAGS) $< -o $@

kademlia_asan: src/kademlia.cpp
	$(CXX) $(COMMON) -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined $< -o $@

bench: kademlia
	./kademlia bench

test: kademlia
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: kademlia_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

clean:
	rm -rf kademlia kademlia_asan kademlia.dSYM kademlia_asan.dSYM tests/__pycache__
