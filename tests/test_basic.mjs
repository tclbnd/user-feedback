import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";

const out = execFileSync("node", ["src/accname.mjs", "run", "examples/simple.jsonl"], { encoding: "utf8" })
  .trim()
  .split(/\r?\n/)
  .map((l) => JSON.parse(l));

assert.equal(out[0].name, "Save");
assert.equal(out[1].name, "Cancel");
assert.equal(out[2].role, "button");
assert.deepEqual(out[3].order, ["b1", "b2"]);
console.log("test_basic ok");
