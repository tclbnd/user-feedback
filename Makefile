all:
	node --check src/accname.mjs

test:
	node tests/test_basic.mjs

clean:
	rm -rf .tmp_*
