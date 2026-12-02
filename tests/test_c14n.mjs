import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { C14nError, canonicalizeXml, evaluateCase } from "../src/c14n.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("canonicalizes basic document fixture", () => {
  const c = JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", "basic_doc.json"), "utf8"));
  const rep = evaluateCase(c);
  assert.equal(rep.valid, true);
  assert.equal(rep.canonical_xml, '<doc a="1" b="2"><item></item></doc>');
  assert.equal(rep.byte_length, 36);
});

test("rejects mismatched XML tags", () => {
  assert.throws(() => canonicalizeXml("<doc><item></doc>"), C14nError);
});
