CXX := c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all test asan clean

all: raftlog

raftlog: src/raftlog.cpp
	$(CXX) $(CXXFLAGS) -o raftlog src/raftlog.cpp

test: all
	python3 tests/test_basic.py

asan:
	$(CXX) $(ASAN_FLAGS) -o raftlog_asan src/raftlog.cpp
	python3 tests/test_asan.py

clean:
	rm -f raftlog raftlog_asan
