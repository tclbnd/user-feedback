import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import { evaluateSession } from "../src/dpop.mjs";

test("accepts basic bound request fixture", () => {
  const spec = JSON.parse(fs.readFileSync(new URL("../fixtures/basic_token_bind.json", import.meta.url), "utf8"));
  const out = evaluateSession(spec);
  assert.equal(out.valid, true);
  assert.equal(out.accepted, 1);
  assert.equal(out.rejected, 0);
  assert.equal(out.results[0].alg, "ES256");
  assert.equal(out.results[0].htm, "GET");
});

test("rejects request when DPoP header is absent", () => {
  const out = evaluateSession({
    name: "missing_header",
    requests: [{ id: "m1", now: 1700000100, method: "GET", url: "https://api.example.com/v1/orders", headers: [] }],
  });
  assert.equal(out.valid, false);
  assert.equal(out.rejected, 1);
  assert.equal(out.results[0].error_code, "invalid_dpop_proof");
});
