import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { auditPackage, cleanStyle } from "../mapshield.mjs";

test("a simple vector style retains popup formatting", () => {
  const input = {
    id: "walk", version: 8,
    sources: { ground: { type: "vector", tiles: ["/tiles/{z}/{x}/{y}.pbf"] } },
    layers: [{ id: "museums", type: "symbol", source: "ground", popup: "<b>Museum</b>" }],
  };
  const result = cleanStyle(input);
  assert.equal(result.accepted, true);
  assert.equal(result.style.layers[0].popup, "<b>Museum</b>");
});

test("unsupported cleartext tile endpoint is rejected", () => {
  const decision = cleanStyle({
    id: "park", version: 8, sources: { park: { type: "vector", url: "http://tiles.example.org/park" } }, layers: [],
  });
  assert.deepEqual(decision.reasons, ["tile-url"]);
});

test("audit reports the original position of the sample marker", () => {
  const home = fileURLToPath(new URL("../examples/release", import.meta.url));
  const report = auditPackage(home);
  assert.deepEqual(report.markers, [{
    path: "navigation/entry.mjs", token: "MAP_MARK_MUSEUM_GATE", line: 0, column: 3,
    original: { source: "navigation/route.ts", line: 3, column: 2 },
  }]);
});
