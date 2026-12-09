CC ?= cc
CFLAGS ?= -O3
WARN := -std=c11 -Wall -Wextra -Wpedantic
SAN := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer
LEAK_CHECK := $(if $(filter Darwin,$(shell uname -s)),0,1)

.PHONY: all test bench asan clean

all: mqttstream

mqttstream: src/mqttstream.c
	$(CC) $(WARN) $(CFLAGS) $(LDFLAGS) -o $@ $<

mqttstream_asan: src/mqttstream.c
	$(CC) $(WARN) $(SAN) $(LDFLAGS) -o $@ $<

test: mqttstream
	python3 -B -m unittest discover -s tests -p test_basic.py

bench: mqttstream
	./mqttstream bench

asan: mqttstream_asan
	ASAN_OPTIONS=halt_on_error=1:detect_leaks=$(LEAK_CHECK) UBSAN_OPTIONS=halt_on_error=1 python3 -B -m unittest discover -s tests -p test_asan.py

clean:
	rm -f mqttstream mqttstream_asan
	@if [ -d mqttstream_asan.dSYM ]; then rm -r mqttstream_asan.dSYM; fi
