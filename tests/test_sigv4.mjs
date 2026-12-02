import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { verifySigV4 } from "../src/sigv4.mjs";

test("verifies basic GET Authorization header fixture", () => {
  const input = JSON.parse(fs.readFileSync(new URL("../fixtures/basic_get.json", import.meta.url), "utf8"));
  const res = verifySigV4(input);
  assert.equal(res.valid, true);
  assert.equal(res.mode, "header");
  assert.equal(res.access_key, "AKIAIOSFODNN7EXAMPLE");
});

test("rejects request when Authorization signature is tampered", () => {
  const input = JSON.parse(fs.readFileSync(new URL("../fixtures/basic_get.json", import.meta.url), "utf8"));
  const headers = input.request.headers.map(([k, v]) =>
    k.toLowerCase() === "authorization" ? [k, v.slice(0, -1) + (v.endsWith("0") ? "1" : "0")] : [k, v]
  );
  const res = verifySigV4({ ...input, request: { ...input.request, headers } });
  assert.equal(res.valid, false);
  assert.ok(res.error);
});
