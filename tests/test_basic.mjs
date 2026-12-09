import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("../formshield.mjs", import.meta.url));
const run = (mode, argument) => JSON.parse(execFileSync(process.execPath, [script, mode, argument], { encoding: "utf8" }));

function workspace(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "formshield-basic-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return directory;
}

test("preserve a normal city control and approval rule", (t) => {
  const input = path.join(workspace(t), "form.json");
  const config = {
    schema: { type: "object", properties: { city: { type: "string" } } },
    fields: [{ id: "city", validateWhen: "length(city) >= 2", hint: "<p>Choose a city.</p>",
      dataSource: { url: "https://forms.example.test/options", labelKey: "label", valueKey: "id" } }],
    workflow: [{ id: "approve", when: "filled(city)" }],
    submit: { url: "https://forms.example.test/submit" },
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  assert.equal(report.ok, true);
  assert.deepEqual(report.config, config);
  assert.deepEqual(report.form_violations, []);
});

test("audit a registered renderer entry", (t) => {
  const root = workspace(t);
  const asset = "publish/render.mjs";
  const body = "export const version = 1;\n";
  fs.mkdirSync(path.join(root, "publish"));
  fs.writeFileSync(path.join(root, asset), body);
  const integrity = "sha512-" + createHash("sha512").update(body).digest("base64");
  fs.writeFileSync(path.join(root, "form-release.json"), JSON.stringify({ entry: { path: asset, integrity } }));
  const report = run("audit", root);
  assert.equal(report.ok, true);
  for (const key of ["orphan_assets", "broken_refs", "sri_failures", "import_cycles", "secret_findings"]) {
    assert.deepEqual(report[key], []);
  }
});
