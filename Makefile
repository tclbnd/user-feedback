CXX ?= c++
CXXFLAGS ?= -O3
WARNINGS := -Wall -Wextra -Wpedantic
SOURCE := src/tricolorgc.cpp
SANFLAGS := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
ifeq ($(shell uname -s),Linux)
SANFLAGS += -fno-pie -no-pie
endif

.PHONY: all test asan clean
all: tricolorgc

tricolorgc: $(SOURCE)
	$(CXX) -std=c++17 $(CXXFLAGS) $(WARNINGS) $< -o $@

tricolorgc_asan: $(SOURCE)
	$(CXX) -std=c++17 $(SANFLAGS) $(WARNINGS) $< -o $@

test: tricolorgc
	python3 -B -m unittest discover -s tests -p test_basic.py

asan: tricolorgc_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

clean:
	rm -rf tricolorgc tricolorgc_asan tricolorgc.dSYM tricolorgc_asan.dSYM tests/__pycache__
