// Root-level entry so a bare `node --test` (default discovery looks for
// `test.mjs` / `*.test.mjs` / `test/`) also executes the dpopgate suite
// living in tests/test_dpop.mjs.
import "./tests/test_dpop.mjs";
