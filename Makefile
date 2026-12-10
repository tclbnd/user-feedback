all:
	node --check src/accname.mjs
	node --check src/engine.mjs

test:
	node tests/test_basic.mjs

verify:
	node tests/verify.mjs

clean:
	rm -rf .tmp_*
