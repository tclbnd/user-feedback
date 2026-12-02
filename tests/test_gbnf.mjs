import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { evaluateCase } from "../src/gbnf.mjs";

test("basic literal fixture matches prefixes", () => {
  const data = JSON.parse(fs.readFileSync(new URL("../fixtures/basic_literal.json", import.meta.url), "utf8"));
  const rep = evaluateCase(data);
  assert.equal(rep.valid, true);
  assert.equal(rep.results[0].allowed_ascii, "o");
  assert.equal(rep.results[1].allowed_ascii, "kp");
  assert.equal(rep.results[2].can_end, true);
  assert.equal(rep.results[3].prefix_valid, false);
});

test("missing start rule throws", () => {
  assert.throws(() => evaluateCase({ grammar: 'other ::= "hi"', queries: [] }));
});
