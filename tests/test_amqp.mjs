import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { AmqpError, parseAmqpStream } from "../src/amqp.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("parses basic method and single body fixture", () => {
  const buf = fs.readFileSync(path.join(ROOT, "fixtures", "basic_method.amqp"));
  const rep = parseAmqpStream(buf);
  assert.equal(rep.valid, true);
  assert.deepEqual(rep.protocol, { major: 0, minor: 9, revision: 1 });
  assert.equal(rep.frame_count, 4);
  assert.equal(rep.messages.length, 1);
  assert.equal(rep.messages[0].properties.content_type, "text/plain");
  assert.equal(rep.messages[0].body_utf8, "hello");
  assert.equal(rep.messages[0].body_frames, 1);
});

test("rejects non-AMQP header", () => {
  assert.throws(() => parseAmqpStream(Buffer.from("HTTP/1.1 200 OK")), AmqpError);
});
