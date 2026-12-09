import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

function classify(urls, t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ne-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "in.json");
  fs.writeFileSync(file, JSON.stringify({
    remotes: urls.map((u, i) => ({ name: `r${i}`, remoteEntry: u })),
  }));
  return JSON.parse(execFileSync(process.execPath, [tool, "clean", file],
    { encoding: "utf8" }));
}

test("ports, brackets, query strings and disguise forms", (t) => {
  const allowed = [
    "https://cdn.example.test:8443/app/remoteEntry.js",
    "https://[2606:4700:4700::1111]:443/remoteEntry.js",
    "https://cdn.example.test/remoteEntry.js?cb=%2F&x=1",
    "https://a.b.example.co/remoteEntry.mjs",
  ];
  const blocked = [
    "https://[::1]:443/remoteEntry.js",
    "https://[fe80::1%25eth0]/remoteEntry.js",
    "https://cdn.example.test:443@evil.test/remoteEntry.js",
    "https://cdn.example.test/remoteEntry.js?x=1#frag",
    "https://cdn.example.test/REMOTEENTRY.JS",
    "https://cdn.example.test/remoteEntry.js/",
    "https:///remoteEntry.js",
    "https://cdn.example.test/remoteEntry.js%00",
    "https://[v1.oh]/remoteEntry.js",
    "https://[gggg::]/remoteEntry.js",
  ];
  const report = classify([...blocked, ...allowed], t);
  const kept = report.config.remotes.map(r => r.name);
  blocked.forEach((_, i) => assert.ok(!kept.includes(`r${i}`), `should block ${blocked[i]}`));
  allowed.forEach((_, i) => assert.ok(kept.includes(`r${blocked.length + i}`),
    `should allow ${allowed[i]}`));
});
