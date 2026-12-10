CXX ?= c++
CXXFLAGS ?= -O3 -std=c++17 -Wall -Wextra
DIAGNOSTIC_FLAGS := -O2 -std=c++17 -Wall -Wextra -g -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
ifeq ($(shell uname -s),Linux)
DIAGNOSTIC_FLAGS += -fno-pie -no-pie
endif
export TMPDIR := $(CURDIR)/.tmp
SOURCES := src/main.cpp src/vortex2d.cpp src/grid.cpp
HEADERS := src/model.hpp src/grid.hpp

all: vortex2d

vortex2d: $(SOURCES) $(HEADERS)
	@mkdir -p $(TMPDIR)
	$(CXX) $(CXXFLAGS) $(SOURCES) -o $@

vortex2d_asan: $(SOURCES) $(HEADERS)
	@mkdir -p $(TMPDIR)
	$(CXX) $(DIAGNOSTIC_FLAGS) $(SOURCES) -o $@

test: vortex2d
	python3 -B tests/test_basic.py

asan: vortex2d vortex2d_asan
	python3 -B tests/test_diagnostics.py

clean:
	rm -f vortex2d vortex2d_asan
	rm -rf vortex2d_asan.dSYM .tmp

.PHONY: all test asan clean
