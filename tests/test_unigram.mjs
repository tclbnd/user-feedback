import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { evaluateCase } from "../src/unigram.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("basic_ascii normalize and encode", () => {
  const data = JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures/basic_ascii.json"), "utf8"));
  const rep = evaluateCase(data);
  assert.equal(rep.valid, true);
  assert.equal(rep.results[0].normalized, "\u2581hello\u2581world");
  assert.deepEqual(rep.results[1].pieces, ["\u2581hello", "\u2581world"]);
});

test("basic_ascii decode roundtrip", () => {
  const data = JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures/basic_ascii.json"), "utf8"));
  const rep = evaluateCase(data);
  assert.equal(rep.valid, true);
  assert.equal(rep.results[2].text, "hello world");
});
