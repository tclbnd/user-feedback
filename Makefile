CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan bench clean

all: posegraph

posegraph: src/posegraph.cpp
	$(CXX) $(CXXFLAGS) src/posegraph.cpp -o posegraph

posegraph_asan: src/posegraph.cpp
	$(CXX) $(ASAN_FLAGS) src/posegraph.cpp -o posegraph_asan

test: all
	python3 -B -m unittest discover -s tests -p 'test_basic.py' -v

asan: posegraph_asan
	python3 -B -m unittest discover -s tests -p 'test_asan.py' -v

bench: all
	./posegraph bench

clean:
	python3 -B -c 'from pathlib import Path; import shutil; [Path(p).unlink(missing_ok=True) for p in ("posegraph", "posegraph_asan")]; [shutil.rmtree(p) for p in (Path("posegraph.dSYM"), Path("posegraph_asan.dSYM"), Path("__pycache__"), Path("tests/__pycache__")) if p.is_dir()]'
