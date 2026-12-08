import "./setup_env.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { sanitizeSvg } from "../svgshield.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const corpus = JSON.parse(fs.readFileSync(path.join(here, "fuzz_corpus.json"), "utf8"));

const MUST_NOT_CONTAIN = [
  "javascript", "vbscript", "expression", "onload", "onerror", "onclick",
  "ontoggle", "onbegin", "onend", "foreignobject", "<script", "<style",
  "iframe", "<a ", "@import", "-moz-binding", "behavior", "data:text",
  "http://evil", "https://evil",
];

test("adversarial corpus is blocked and idempotent", () => {
  for (const input of corpus) {
    const once = sanitizeSvg(input).svg;
    const twice = sanitizeSvg(once).svg;
    assert.equal(twice, once, "not idempotent: " + input);
    const low = once.toLowerCase();
    for (const bad of MUST_NOT_CONTAIN) {
      assert.equal(low.includes(bad), false, "leak " + bad + " in " + once);
    }
  }
});

test("corpus size is meaningful", () => {
  assert.ok(corpus.length >= 40);
});

