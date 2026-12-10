CXX ?= c++
CXXFLAGS ?= -O3 -std=c++17 -Wall -Wextra
PYTHON ?= python3

.PHONY: all test bench asan clean
all: mincostflow

mincostflow: src/mincostflow.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(LDFLAGS) $< -o $@

mincostflow_asan: src/mincostflow.cpp
	$(CXX) $(CPPFLAGS) -O1 -std=c++17 -Wall -Wextra -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all $(LDFLAGS) $< -o $@

test: mincostflow
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

bench: mincostflow
	./mincostflow bench

asan: mincostflow_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 $(PYTHON) -B -m unittest discover -s tests -p test_asan.py

clean:
	rm -f mincostflow mincostflow_asan
	rm -rf mincostflow.dSYM mincostflow_asan.dSYM tests/__pycache__
