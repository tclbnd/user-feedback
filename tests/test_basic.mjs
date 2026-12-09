import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

const cli = fileURLToPath(new URL("../mailshield.mjs", import.meta.url));
function run(...args) {
  return JSON.parse(execFileSync(process.execPath, [cli, ...args], { encoding: "utf8" }));
}

test("monthly notice keeps approved mail fields and layout", () => {
  const report = run("clean", fileURLToPath(new URL("../examples/notice.json", import.meta.url)));
  const [notice] = report.config.templates;
  assert.equal(report.ok, true);
  assert.equal(notice.envelope.from, "billing@accounts.example.test");
  assert.deepEqual(notice.envelope.headers, { "x-department": "Finance" });
  assert.equal(notice.links.unsubscribe, "https://preferences.example.test/subscriptions");
  assert.equal(notice.html, '<table><tr><td style="color: navy">Monthly statement</td></tr></table>');
});

test("registered template with matching bytes is clean", (context) => {
  const root = mkdtempSync(join(tmpdir(), "notice-basic-"));
  context.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, "mail"));
  const file = "mail/statement.html";
  const body = "<p>Monthly statement</p>";
  const integrity = "sha384-" + createHash("sha384").update(body).digest("base64");
  writeFileSync(join(root, file), body);
  writeFileSync(join(root, "mail-release.json"), JSON.stringify({ templates: { statement: { file, integrity } } }));
  assert.deepEqual(run("audit", root), { ok: true, orphan_assets: [], broken_refs: [],
    sri_failures: [], import_cycles: [], secret_findings: [] });
});
