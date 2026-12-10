NODE := node

all:
	@$(NODE) --check src/rxgraph.mjs

test:
	$(NODE) tests/test_basic.mjs

bench:
	$(NODE) src/rxgraph.mjs bench

clean:
	rm -rf __pycache__ tests/__pycache__ .demo_*.ops

.PHONY: all test bench clean
