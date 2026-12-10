CXX ?= c++
COMMON_FLAGS := -std=c++17 -Wall -Wextra -Wpedantic -pthread
SAN_FLAGS := -fsanitize=address,undefined -fno-omit-frame-pointer

all: cowbtree

cowbtree: src/cowbtree.cpp
	$(CXX) $(CPPFLAGS) $(COMMON_FLAGS) $(CXXFLAGS) -O3 $< $(LDFLAGS) -o $@

cowbtree_asan: src/cowbtree.cpp
	$(CXX) $(CPPFLAGS) $(COMMON_FLAGS) $(CXXFLAGS) -O1 -g $(SAN_FLAGS) $< $(LDFLAGS) -o $@

test: cowbtree
	python3 -B tests/test_basic.py

asan: cowbtree_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 python3 -B tests/test_asan.py

bench: cowbtree
	python3 -B -c 'import subprocess, tempfile; d = tempfile.TemporaryDirectory(dir="."); subprocess.run(["./cowbtree", "bench", d.name], check=True)'

clean:
	python3 -B -c 'from pathlib import Path; import shutil; [Path(p).unlink(missing_ok=True) for p in ("cowbtree", "cowbtree_asan")]; [shutil.rmtree(p) for p in (Path("cowbtree.dSYM"), Path("cowbtree_asan.dSYM"), Path("__pycache__"), Path("src/__pycache__"), Path("tests/__pycache__")) if p.is_dir()]'

.PHONY: all test asan bench clean
