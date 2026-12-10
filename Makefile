CXXFLAGS ?= -O3
COMMON := -std=c++17 -Wall -Wextra -Wpedantic
SANITIZE := -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
export TMPDIR := $(CURDIR)/.tmp

all: loghmm

loghmm: src/loghmm.cpp
	@mkdir -p "$(TMPDIR)"
	$(CXX) $(COMMON) $(CXXFLAGS) -o $@ $<

loghmm_asan: src/loghmm.cpp
	@mkdir -p "$(TMPDIR)"
	$(CXX) $(COMMON) $(SANITIZE) -o $@ $<

test: loghmm
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: loghmm_asan
	UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

bench: loghmm
	./loghmm bench

clean:
	rm -f loghmm loghmm_asan
	rm -rf loghmm_asan.dSYM .tmp

.PHONY: all test asan bench clean
