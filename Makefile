CXX ?= c++
CXXFLAGS ?= -O3 -std=c++17 -Wall -Wextra -Wpedantic
SAN_FLAGS = -O1 -g -std=c++17 -Wall -Wextra -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer
PYTHON ?= python3

.PHONY: all test asan clean
all: paxoslog

paxoslog: src/paxoslog.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $< $(LDFLAGS) -o $@

paxoslog_asan: src/paxoslog.cpp
	$(CXX) $(CPPFLAGS) $(SAN_FLAGS) $< $(LDFLAGS) -o $@

test: paxoslog
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py -v

asan: paxoslog_asan
	$(PYTHON) -B -m unittest discover -s tests -p test_asan.py -v

clean:
	rm -f paxoslog paxoslog_asan
	rm -rf paxoslog.dSYM paxoslog_asan.dSYM tests/__pycache__
