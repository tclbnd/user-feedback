CXX ?= c++
CPPFLAGS ?=
CXXFLAGS ?= -O3 -Wall -Wextra
LDFLAGS ?=
COMMON = -std=c++17 -pthread -ffp-contract=off

all: spgemm

spgemm: src/spgemm.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(COMMON) $(LDFLAGS) -o $@ $<

spgemm_asan: src/spgemm.cpp
	$(CXX) $(CPPFLAGS) $(COMMON) -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer $(LDFLAGS) -o $@ $<

test: spgemm
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: spgemm_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

bench: spgemm
	./spgemm bench

clean:
	rm -f spgemm spgemm_asan
	rm -rf spgemm_asan.dSYM tests/__pycache__

.PHONY: all test asan bench clean
