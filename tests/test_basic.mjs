import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("pdfshield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe report template", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdf-t1-"));
  try {
    const fp = path.join(tmp, "tpl.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        metadata: { title: "Q4 Financial Summary", author: "Finance", custom: { department: "HQ" } },
        styles: ['.h1{color:#111;background:url("/static/logo.png");}'],
        html: '<section><h1>Report</h1><img src="/static/chart.png"></section>',
        assets: [{ id: "logo", url: "/static/logo.png", kind: "image" }],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_ssrf, 0);
    assert.equal(res.blocked_action, 0);
    assert.equal(res.blocked_xss, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid report dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pdf-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const ren = Buffer.from("export const r=1;\n");
    const tpl = Buffer.from("<html><body>ok</body></html>");
    fs.writeFileSync(path.join(assets, "renderer.js"), ren);
    fs.writeFileSync(path.join(assets, "invoice.html"), tpl);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "report-manifest.json"),
      JSON.stringify({
        rendererEntry: { file: "assets/renderer.js", integrity: sri(ren) },
        templates: { invoice: { file: "assets/invoice.html", partials: [], fonts: [], integrity: sri(tpl) } },
        partials: {},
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
