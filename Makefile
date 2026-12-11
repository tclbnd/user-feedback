CXX ?= c++
CXXFLAGS ?= -O3
STANDARD = -std=c++17 -Wall -Wextra -Wpedantic
SANITIZERS = -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all

.PHONY: all test asan bench clean
all: lbm2d

lbm2d: src/lbm2d.cpp Makefile
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(STANDARD) $< $(LDFLAGS) -o $@

lbm2d_asan: src/lbm2d.cpp Makefile
	$(CXX) $(CPPFLAGS) $(STANDARD) $(SANITIZERS) $< $(LDFLAGS) -o $@

test: lbm2d
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: lbm2d_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

bench: lbm2d
	./lbm2d bench

clean:
	rm -rf lbm2d lbm2d_asan *.dSYM tests/__pycache__
