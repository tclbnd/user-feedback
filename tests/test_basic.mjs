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

const baseSchema = {
  type: "object",
  properties: { city: { type: "string" }, region: { type: "string" }, amount: { type: "number" } },
};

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

test("conditions only see declared schema fields and follow the grammar", (t) => {
  const input = path.join(workspace(t), "form.json");
  const config = {
    schema: baseSchema,
    fields: [
      { id: "good", visibleWhen: 'filled(fields.city) && region == "north"' },
      { id: "outside", visibleWhen: "filled(window.top)" },
      { id: "undeclared", visibleWhen: "unknown == 1" },
      { id: "broken", validateWhen: "length(city) >=" },
      { id: "reserved", visibleWhen: "constructor == 1" },
    ],
    workflow: [{ id: "step", when: "filled(city)" }, { id: "bad", when: "eval(city)" }],
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  const field = (id) => report.config.fields.find((item) => item.id === id);
  assert.equal(field("good").visibleWhen, 'filled(fields.city) && region == "north"');
  assert.equal(Object.hasOwn(field("outside"), "visibleWhen"), false);
  assert.equal(Object.hasOwn(field("undeclared"), "visibleWhen"), false);
  assert.equal(Object.hasOwn(field("broken"), "validateWhen"), false);
  assert.equal(Object.hasOwn(field("reserved"), "visibleWhen"), false);
  assert.equal(report.blocked_expressions, 5);
  assert.ok(report.form_violations.includes("field:outside:visibleWhen"));
  assert.ok(report.form_violations.includes("step:bad:when"));
  assert.deepEqual(report.config.workflow[0], { id: "step", when: "filled(city)" });
});

test("linkage and submit endpoints must be public unambiguous HTTPS", (t) => {
  const input = path.join(workspace(t), "form.json");
  const config = {
    schema: baseSchema,
    fields: [
      { id: "ok", dataSource: { url: "https://forms.example.test/options/1", dependsOn: ["region"] } },
      { id: "http", dataSource: { url: "http://forms.example.test/draft" } },
      { id: "internal", dataSource: { url: "https://service.internal/options" } },
      { id: "userinfo", dataSource: { url: "https://user:pass@example.com/x" } },
      { id: "traversal", dataSource: { url: "https://example.com/../secret" } },
      { id: "baddep", dataSource: { url: "https://example.com/x", dependsOn: ["ghost"] } },
      { id: "badkey", dataSource: { url: "https://example.com/x", valueKey: "1bad" } },
    ],
    submit: { url: "https://10.0.0.5/collect" },
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  const field = (id) => report.config.fields.find((item) => item.id === id);
  assert.ok(field("ok").dataSource);
  for (const id of ["http", "internal", "userinfo", "traversal", "baddep", "badkey"]) {
    assert.equal(Object.hasOwn(field(id), "dataSource"), false, id);
  }
  assert.equal(Object.hasOwn(report.config, "submit"), false);
  assert.equal(report.blocked_endpoints, 7);
  assert.deepEqual(report.form_violations.filter((v) => v.endsWith("dataSource")).length, 6);
  assert.ok(report.form_violations.includes("form:submit"));
});

test("hints and help are sanitized without executing anything and stay stable", (t) => {
  const input = path.join(workspace(t), "form.json");
  const config = {
    schema: baseSchema,
    fields: [{
      id: "f",
      hint: '<p>Hi <strong>there</strong></p><script>alert(1)</script><a href="javascript:alert(1)">x</a>',
      helpHtml: '<img src="https://example.test/a.png" alt="A"><iframe src="x"></iframe>',
      helpStyle: "COLOR: Navy; position: fixed; text-align: CENTER",
    }],
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  const field = report.config.fields[0];
  assert.equal(field.hint, "<p>Hi <strong>there</strong></p><a>x</a>");
  assert.equal(field.helpHtml, '<img src="https://example.test/a.png" alt="A">');
  assert.equal(field.helpStyle, "color: navy; text-align: center");
  assert.ok(!field.hint.includes("script") && !field.helpHtml.includes("iframe"));
  assert.equal(report.sanitized_fields, 3);
  // Idempotent: cleaning again produces identical content.
  fs.writeFileSync(input, JSON.stringify(report.config));
  const again = run("clean", input);
  assert.equal(again.config.fields[0].hint, field.hint);
  assert.equal(again.config.fields[0].helpHtml, field.helpHtml);
  assert.equal(again.config.fields[0].helpStyle, field.helpStyle);
  assert.equal(again.sanitized_fields, 0);
});

test("prototype pollution keys are removed recursively and counted", (t) => {
  const input = path.join(workspace(t), "form.json");
  const config = {
    schema: baseSchema,
    fields: [{ id: "f", hint: "x", __proto__: { polluted: true } }],
    constructor: {},
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  assert.equal(Object.hasOwn(report.config, "constructor"), false);
  assert.equal(Object.hasOwn(report.config.fields[0], "__proto__"), false);
  assert.equal(report.removed_keys, 2);
});

test("violation keys fall back to array position and stay sorted", (t) => {
  const input = path.join(workspace(t), "form.json");
  const config = {
    schema: baseSchema,
    fields: [{ visibleWhen: "nope == 1" }, { id: "z", visibleWhen: "also == 1" }, { id: "a", visibleWhen: "bad == 1" }],
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  assert.deepEqual(report.form_violations, ["field:0:visibleWhen", "field:a:visibleWhen", "field:z:visibleWhen"]);
});

function writeRelease(root, manifest, files) {
  fs.mkdirSync(path.join(root, "publish"), { recursive: true });
  for (const [name, body] of Object.entries(files)) {
    const full = path.join(root, name);
    fs.mkdirSync(path.dirname(full), { recursive: true });
    fs.writeFileSync(full, body);
  }
  fs.writeFileSync(path.join(root, "form-release.json"), JSON.stringify(manifest));
}

test("audit finds orphans, missing files, invalid paths and invalid keys", (t) => {
  const root = workspace(t);
  const body = "export const x = 1;\n";
  writeRelease(root, {
    entry: { path: "publish/ui.mjs", integrity: "sha384-" + createHash("sha384").update(body).digest("base64"),
      requires: ["control:city", "control:ghost", "chunk:../bad", "weird:name"] },
    controls: { city: { path: "publish/controls/city.mjs", critical: true } },
  }, {
    "publish/ui.mjs": body,
    "publish/controls/city.mjs": body,
    "publish/retired.mjs": body,
    "publish/retired.mjs.map": "{}",
  });
  const report = run("audit", root);
  assert.deepEqual(report.orphan_assets, ["publish/retired.mjs"]);
  const reasons = Object.fromEntries(report.broken_refs.map((r) => [r.ref, r.reason]));
  assert.equal(reasons["control:ghost"], "missing_key");
  assert.equal(reasons["chunk:../bad"], "invalid_key");
  assert.equal(reasons["weird:name"], "invalid_key");
  // A critical resource without a strong digest is flagged; map files are not orphans.
  assert.ok(report.sri_failures.some((f) => f.entry === "control:city" && f.reason === "weak_or_missing_sri"));
});

test("audit rejects paths that escape publish and flags invalid references", (t) => {
  const root = workspace(t);
  const body = "export const x = 1;\n";
  writeRelease(root, {
    entry: { path: "../outside.mjs" },
    controls: { ok: { path: "publish/ok.mjs", critical: true, requires: ["control:bad name"] } },
  }, { "publish/ok.mjs": body });
  const report = run("audit", root);
  const reasons = Object.fromEntries(report.broken_refs.map((r) => [r.entry + "|" + r.ref, r.reason]));
  assert.equal(reasons["renderer|../outside.mjs"], "invalid_path");
  assert.equal(reasons["control:ok|control:bad name"], "invalid_key");
  // A critical resource present on disk with no digest still reports weak SRI.
  assert.ok(report.sri_failures.some((f) => f.entry === "control:ok"));
});

test("audit reads relative external source maps and skips files without a mapping point", (t) => {
  const root = workspace(t);
  // Generated file has no credential literal at all, so even though the map
  // carries sourcesContent, nothing is reported.
  const mapBody = JSON.stringify({
    version: 3, sources: ["origin.ts"], sourcesContent: ['const token = "secretvalue123";'],
    mappings: "AAAA",
  });
  const genBody = "export const z = 2;\n//# sourceMappingURL=gen.js.map\n";
  writeRelease(root, {
    entry: { path: "publish/gen.js", integrity: "sha384-" + createHash("sha384").update(genBody).digest("base64") },
  }, { "publish/gen.js": genBody, "publish/gen.js.map": mapBody });
  const report = run("audit", root);
  assert.deepEqual(report.secret_findings, []);
  // The external .map file is excluded from orphan assets.
  assert.deepEqual(report.orphan_assets, []);
});

test("audit follows an external map back to the original credential location", (t) => {
  const root = workspace(t);
  const literal = 'const githubToken = "ghp_' + "a".repeat(40) + '";';
  const mapBody = JSON.stringify({
    version: 3, sourceRoot: "src", sources: ["origin.ts"],
    sourcesContent: [literal + "\nexport const z = 2;\n"], mappings: "AAAA",
  });
  const genBody = literal + "\nexport const z = 2;\n//# sourceMappingURL=gen.js.map\n";
  writeRelease(root, {
    entry: { path: "publish/gen.js", integrity: "sha384-" + createHash("sha384").update(genBody).digest("base64") },
  }, { "publish/gen.js": genBody, "publish/gen.js.map": mapBody });
  const report = run("audit", root);
  assert.equal(report.secret_findings.length, 1);
  const finding = report.secret_findings[0];
  assert.equal(finding.orig_source, "src/origin.ts");
  assert.equal(finding.orig_line, 1);
  assert.equal(finding.kind, "github_token");
});

test("audit detects SRI mismatch before weak digest and reports dependency cycles", (t) => {
  const root = workspace(t);
  const bodyA = "export const a = 1;\n";
  const bodyB = "export const b = 2;\n";
  writeRelease(root, {
    entry: { path: "publish/a.mjs",
      integrity: "sha384-" + createHash("sha384").update("different content").digest("base64"),
      requires: ["control:b"] },
    controls: {
      b: { path: "publish/b.mjs", integrity: "sha384-" + createHash("sha384").update(bodyB).digest("base64"),
        requires: ["renderer"] },
    },
  }, { "publish/a.mjs": bodyA, "publish/b.mjs": bodyB });
  const report = run("audit", root);
  const sri = report.sri_failures.find((f) => f.file === "publish/a.mjs");
  assert.equal(sri.reason, "mismatch");
  assert.deepEqual(report.import_cycles, [["control:b", "renderer", "control:b"]]);
});

test("audit locates credentials through inline and external source maps", (t) => {
  const root = workspace(t);
  const sourceContent = 'const apiKey = "fixture_value_000";\nexport const run = 1;\n';
  const map = Buffer.from(JSON.stringify({
    version: 3, sourceRoot: "fixture", sources: ["sample.ts"], sourcesContent: [sourceContent],
    mappings: "AAAA,QAAQ;AACR",
  })).toString("base64");
  const genBody = 'const apiKey = "fixture_value_000";\nexport const run = 1;\n' +
    "//# sourceMappingURL=data:application/json;charset=utf-8;base64," + map + "\n";
  writeRelease(root, {
    entry: { path: "publish/gen.mjs", integrity: "sha384-" + createHash("sha384").update(genBody).digest("base64") },
  }, { "publish/gen.mjs": genBody });
  const report = run("audit", root);
  assert.equal(report.secret_findings.length, 1);
  const finding = report.secret_findings[0];
  assert.equal(finding.gen_file, "publish/gen.mjs");
  assert.equal(finding.gen_line, 1);
  assert.equal(finding.orig_source, "fixture/sample.ts");
  assert.equal(finding.orig_line, 1);
  assert.equal(finding.kind, "embedded_credential");
});

test("bench stays within the resource budget and reports stable counts", () => {
  const report = JSON.parse(execFileSync(process.execPath, [script, "bench"], { encoding: "utf8" }));
  assert.equal(report.ok, true);
  assert.equal(report.retained, 2688);
  assert.equal(report.audited, 192);
  assert.ok(report.elapsed_sec <= 0.45, "elapsed " + report.elapsed_sec);
});

test("bad arguments and unparseable input use the documented exit codes", (t) => {
  const root = workspace(t);
  const input = path.join(root, "form.json");
  fs.writeFileSync(input, "{not json");
  assert.throws(() => run("clean", input));
  assert.throws(() => run("frobnicate", input));
});

