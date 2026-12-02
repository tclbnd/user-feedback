import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { auditMsgPack } from "../src/msgpack.mjs";

test("basic_rpc fixture decodes cleanly", () => {
  const buf = fs.readFileSync(new URL("../fixtures/basic_rpc.mpk", import.meta.url));
  const rep = auditMsgPack(buf);
  assert.equal(rep.valid, true);
  assert.equal(rep.root_type, "map");
  assert.equal(rep.is_minimal, true);
});

test("empty buffer throws", () => {
  assert.throws(() => auditMsgPack(Buffer.alloc(0)));
});
