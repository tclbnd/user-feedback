CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan bench clean

all: weno1d

weno1d: src/weno1d.cpp
	$(CXX) $(CXXFLAGS) src/weno1d.cpp -o weno1d

weno1d_asan: src/weno1d.cpp
	$(CXX) $(ASAN_FLAGS) src/weno1d.cpp -o weno1d_asan

test: all
	python3 -B -m unittest discover -s tests -p 'test_basic.py' -v

asan: weno1d_asan
	python3 -B -m unittest discover -s tests -p 'test_asan.py' -v

bench: all
	./weno1d bench

clean:
	python3 -B -c 'from pathlib import Path; import shutil; [Path(p).unlink(missing_ok=True) for p in ("weno1d", "weno1d_asan")]; [shutil.rmtree(p) for p in (Path("weno1d.dSYM"), Path("weno1d_asan.dSYM"), Path("__pycache__"), Path("tests/__pycache__")) if p.is_dir()]'
