import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("i18nshield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean basic safe i18n bundle", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "i18n-t1-"));
  try {
    const fp = path.join(tmp, "b.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        baseLocale: "en",
        locales: {
          en: { welcome: "Hello {name}", items: "{count, plural, one {# item} other {# items}}" },
          zh: { welcome: "你好 {name}", items: "{count, plural, other {# 项}}" },
        },
        fallbacks: { zh: "en" },
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_proto, 0);
    assert.equal(res.blocked_icu, 0);
    assert.equal(res.blocked_xss, 0);
    assert.deepEqual(res.fallback_cycles, []);
    assert.deepEqual(res.missing_keys, {});
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit basic valid i18n dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "i18n-t2-"));
  try {
    const locDir = path.join(tmp, "assets/locales");
    fs.mkdirSync(locDir, { recursive: true });
    const rt = Buffer.from("export const i18n = 1;\n");
    const en = Buffer.from(JSON.stringify({ hello: "Hello" }));
    fs.writeFileSync(path.join(tmp, "assets/runtime.js"), rt);
    fs.writeFileSync(path.join(locDir, "en.json"), en);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "i18n-manifest.json"),
      JSON.stringify({
        runtimeEntry: { file: "assets/runtime.js", integrity: sri(rt) },
        baseLocale: "en",
        catalogs: { en: { file: "assets/locales/en.json", expectedKeys: ["hello"], integrity: sri(en) } },
        chunks: {},
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
    assert.deepEqual(res.import_cycles, []);
    assert.deepEqual(res.secret_findings, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
