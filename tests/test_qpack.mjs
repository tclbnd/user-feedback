import test from "node:test";
import assert from "node:assert/strict";
import { decodeSession } from "../src/qpack.mjs";

test("static indexed request", () => {
  const res = decodeSession({
    name: "smoke_static",
    max_table_capacity: 0,
    events: [{ type: "section", stream_id: 0, hex: "0000d1d7c1" }],
  });
  assert.equal(res.valid, true);
  assert.deepEqual(res.sections[0].headers, [
    [":method", "GET"],
    [":scheme", "https"],
    [":path", "/"],
  ]);
});

test("literal with static name reference", () => {
  const res = decodeSession({
    name: "smoke_literal",
    max_table_capacity: 0,
    events: [{ type: "section", stream_id: 4, hex: "000051042f617069" }],
  });
  assert.equal(res.valid, true);
  assert.deepEqual(res.sections[0].headers, [[":path", "/api"]]);
});
