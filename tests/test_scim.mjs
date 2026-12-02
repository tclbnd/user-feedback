import test from "node:test";
import assert from "node:assert/strict";
import { applyPatch } from "../src/scim.mjs";

test("basic top-level replace updates displayName", () => {
  const res = {
    schemas: ["urn:ietf:params:scim:schemas:core:2.0:User"],
    id: "u-101",
    displayName: "Ada L",
  };
  const next = applyPatch(res, {
    schemas: ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
    Operations: [{ op: "replace", path: "displayName", value: "Ada Lovelace" }],
  });
  assert.equal(next.displayName, "Ada Lovelace");
  assert.equal(res.displayName, "Ada L");
});

test("sequential top-level replaces keep final value", () => {
  const res = {
    schemas: ["urn:ietf:params:scim:schemas:core:2.0:User"],
    id: "u-102",
    title: "Engineer",
  };
  const next = applyPatch(res, {
    schemas: ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
    Operations: [
      { op: "replace", path: "title", value: "Senior Engineer" },
      { op: "replace", path: "nickName", value: "Ada" },
    ],
  });
  assert.equal(next.title, "Senior Engineer");
  assert.equal(next.nickName, "Ada");
});
