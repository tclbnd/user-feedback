import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { evaluateCase } from "../src/x509.mjs";

test("accepts basic client certificate within validity window", () => {
  const input = JSON.parse(fs.readFileSync(new URL("../fixtures/client_ok.json", import.meta.url), "utf8"));
  const res = evaluateCase(input);
  assert.equal(res.der_valid, true);
  assert.equal(res.allowed, true);
  assert.equal(res.cert.subject.CN, "orders.svc.internal");
  assert.deepEqual(res.cert.san.dns, ["orders.svc.internal"]);
});

test("rejects certificate after notAfter timestamp", () => {
  const input = JSON.parse(fs.readFileSync(new URL("../fixtures/client_ok.json", import.meta.url), "utf8"));
  const res = evaluateCase({ ...input, now: "2028-01-01T00:00:00Z" });
  assert.equal(res.der_valid, true);
  assert.equal(res.allowed, false);
  assert.ok(res.reasons.length > 0);
});
