CXX ?= c++
CXXFLAGS ?= -O3 -Wall -Wextra -Wpedantic
PYTHON ?= python3

.PHONY: all test asan bench clean
all: pikevm

pikevm: src/pikevm.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++17 $< $(LDFLAGS) -o $@

pikevm_asan: src/pikevm.cpp
	$(CXX) $(CPPFLAGS) -std=c++17 -O1 -g -Wall -Wextra -Wpedantic \
		-fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all $< $(LDFLAGS) -o $@

test: pikevm
	$(PYTHON) -B -m unittest discover -s tests -p test_basic.py

asan: pikevm_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 \
		$(PYTHON) -B -m unittest discover -s tests -p test_asan.py

bench: pikevm
	./pikevm bench

clean:
	rm -rf pikevm pikevm_asan pikevm.dSYM pikevm_asan.dSYM tests/__pycache__
