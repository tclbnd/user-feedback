import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { renderChatTemplate } from "../src/engine.mjs";

const root = path.resolve(import.meta.dirname, "..");

test("renders basic chat messages fixture", () => {
  const data = JSON.parse(fs.readFileSync(path.join(root, "fixtures", "basic_chat.json"), "utf8"));
  const rendered = renderChatTemplate(data.template, data.context, data.options);
  assert.equal(rendered, "<|user|>\nHello\n<|assistant|>\nHi there\n<|assistant|>\n");
});

test("CLI exits with code 2 when no files are provided", () => {
  assert.throws(
    () => execFileSync(process.execPath, [path.join(root, "bin", "render-chat.mjs")], { stdio: "pipe" }),
    (err) => err.status === 2,
  );
});
