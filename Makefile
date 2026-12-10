CXX ?= g++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra
ASANFLAGS := -std=c++17 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Wall -Wextra

.PHONY: all bench asan clean test

all: chroute

chroute: src/chroute.cpp
	$(CXX) $(CXXFLAGS) -o chroute src/chroute.cpp

bench: chroute
	./chroute bench

asan: src/chroute.cpp
	$(CXX) $(ASANFLAGS) -o chroute_asan src/chroute.cpp
	CHROUTE_BIN=./chroute_asan python3 -B -m unittest discover -s tests -p 'test_*.py'
	rm -f chroute_asan

test: chroute
	python3 -B -m unittest discover -s tests -p 'test_*.py'

clean:
	rm -f chroute chroute_asan
