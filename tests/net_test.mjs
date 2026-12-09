import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

const blocked = [
  "https://10.0.0.5/remoteEntry.js",
  "https://192.168.1.1/remoteEntry.js",
  "https://172.16.0.9/remoteEntry.js",
  "https://172.31.255.255/remoteEntry.js",
  "https://127.0.0.1/remoteEntry.js",
  "https://127.1.2.3/remoteEntry.js",
  "https://169.254.1.1/remoteEntry.js",
  "https://100.64.0.1/remoteEntry.js",
  "https://0.0.0.0/remoteEntry.js",
  "https://224.0.0.1/remoteEntry.js",
  "https://255.255.255.255/remoteEntry.js",
  "https://198.18.0.1/remoteEntry.js",
  "https://192.0.2.10/remoteEntry.js",
  "https://198.51.100.7/remoteEntry.js",
  "https://203.0.113.9/remoteEntry.js",
  "https://[::1]/remoteEntry.js",
  "https://[fc00::1]/remoteEntry.js",
  "https://[fe80::1]/remoteEntry.js",
  "https://[ff02::1]/remoteEntry.js",
  "https://[2001:db8::1]/remoteEntry.js",
  "https://[::ffff:127.0.0.1]/remoteEntry.js",
  "https://localhost/remoteEntry.js",
  "https://app.localhost/remoteEntry.js",
  "https://2130706433/remoteEntry.js",
  "https://0x7f000001/remoteEntry.js",
  "https://0177.0.0.1/remoteEntry.js",
  "https://*.example.test/remoteEntry.js",
  "http://cdn.example.test/remoteEntry.js",
  "https://cdn.example.test/remoteEntry.js#frag",
  "https://user:pwd@cdn.example.test/remoteEntry.js",
  "https://cdn.example.test/a/../b/remoteEntry.js",
  "https://cdn.example.test/a/./remoteEntry.js",
  "https://cdn.example.test/a//remoteEntry.js",
  "https://cdn.example.test/remoteEntry.txt",
  "https://cdn.example.test/remoteEntry.jsx",
  "https://singlelabel/remoteEntry.js",
  "https://cdn.example.test/remoteEntry.js?x=1#h",
  "https://cdn.example.test/%2e%2e/remoteEntry.js",
  "https://cdn.example.test/a%5C..%5Cb/remoteEntry.js",
];

const allowed = [
  "https://cdn.example.test/remoteEntry.js",
  "https://cdn.example.test/app/remoteEntry.mjs",
  "https://cdn.example.test/a/b/remoteEntry.js?v=2",
  "https://8.8.8.8/remoteEntry.js",
  "https://1.1.1.1/remoteEntry.js",
  "https://172.32.0.1/x/remoteEntry.js",
  "https://[2606:4700:4700::1111]/remoteEntry.js",
  "https://sub.domain.co.uk/remoteEntry.js",
];

// Build a config exercising every URL and run the CLI
test("public HTTPS entry classification across special-purpose ranges", (t) => {
  const remotes = [];
  blocked.forEach((url, i) => remotes.push({ name: `blk${i}`, remoteEntry: url }));
  allowed.forEach((url, i) => remotes.push({ name: `ok${i}`, remoteEntry: url }));
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "net-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "in.json");
  fs.writeFileSync(file, JSON.stringify({ remotes }));
  const out = JSON.parse(execFileSync(process.execPath, [tool, "clean", file],
    { encoding: "utf8" }));
  const retainedNames = out.config.remotes.map(r => r.name);
  for (let i = 0; i < allowed.length; i++) {
    assert.ok(retainedNames.includes(`ok${i}`), `should allow: ${allowed[i]}`);
  }
  for (let i = 0; i < blocked.length; i++) {
    assert.ok(!retainedNames.includes(`blk${i}`), `should block: ${blocked[i]}`);
  }
});
