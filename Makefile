CXX ?= c++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra -Wpedantic
ASAN_FLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra -Wpedantic

.PHONY: all test asan bench clean

all: eevdf

eevdf: src/eevdf.cpp
	$(CXX) $(CXXFLAGS) src/eevdf.cpp -o eevdf

eevdf_asan: src/eevdf.cpp
	$(CXX) $(ASAN_FLAGS) src/eevdf.cpp -o eevdf_asan

test: all
	python3 -B -m unittest discover -s tests -p 'test_basic.py' -v

asan: eevdf_asan
	python3 -B -m unittest discover -s tests -p 'test_asan.py' -v

bench: all
	./eevdf bench

clean:
	python3 -B -c 'from pathlib import Path; import shutil; [Path(p).unlink(missing_ok=True) for p in ("eevdf", "eevdf_asan")]; [shutil.rmtree(p) for p in (Path("eevdf.dSYM"), Path("eevdf_asan.dSYM"), Path("__pycache__"), Path("tests/__pycache__")) if p.is_dir()]'
