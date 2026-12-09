import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "vttshield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("basic clean preserves safe WebVTT cues and styles", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vtt-b1-"));
  const p = path.join(dir, "ok.vtt");
  fs.writeFileSync(
    p,
    "WEBVTT\n\nSTYLE\n::cue { color: #ffffff; opacity: 0.9; }\n\n00:00:01.000 --> 00:00:03.000 align:center\n<v Alice>Hello <b>world</b></v>\n"
  );
  const d = runCli(["clean", p]);
  assert.equal(d.ok, true);
  assert.equal(d.cues, 1);
  assert.ok(d.vtt.includes("color: #ffffff"));
  assert.ok(d.vtt.includes("<b>world</b>"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic audit passes clean player manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vtt-b2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "export const ok = true;\n";
  fs.writeFileSync(path.join(dir, "assets/player.js"), body);
  const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(
    path.join(dir, "player-manifest.json"),
    JSON.stringify({
      playerEntry: { file: "assets/player.js", integrity: sri },
      chunks: {},
      tracks: [],
      playlists: [],
    })
  );
  const d = runCli(["audit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.orphan_assets, []);
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.sri_failures, []);
  fs.rmSync(dir, { recursive: true, force: true });
});
