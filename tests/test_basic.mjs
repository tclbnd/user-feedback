import "./setup_env.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { sanitizeSvg, auditBuild } from "../svgshield.mjs";

test("preserves basic geometric svg", () => {
  const r = sanitizeSvg('<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8" fill="#09f"/></svg>');
  assert.equal(r.ok, true);
  assert.match(r.svg, /viewBox="0 0 24 24"/);
  assert.match(r.svg, /<circle /);
});

test("drops plain script tag", () => {
  const r = sanitizeSvg('<svg><script>alert(1)</script><rect x="0" y="0" width="10" height="10"/></svg>');
  assert.equal(r.svg.includes("script"), false);
  assert.equal(r.svg.includes("alert"), false);
});

test("drops inline onclick handler", () => {
  const r = sanitizeSvg('<svg><rect x="1" y="1" onclick="alert(1)"/></svg>');
  assert.equal(r.svg.includes("onclick"), false);
});

test("keeps local fragment use href", () => {
  const r = sanitizeSvg('<svg><defs><circle id="dot" cx="2" cy="2" r="2"/></defs><use href="#dot"/></svg>');
  assert.match(r.svg, /href="#dot"/);
});

test("detects external sourcemap reference", () => {
  const dir = fs.mkdtempSync(path.join(process.env.SHIELD_TMP || os.tmpdir(), "svgshield-t-"));
  try {
    fs.writeFileSync(path.join(dir, "app.js"), "console.log(1);\n//# sourceMappingURL=app.js.map\n");
    fs.writeFileSync(path.join(dir, "app.js.map"), JSON.stringify({
      version: 3, sources: ["src/main.js"], sourcesContent: ["console.log(1);"], mappings: "AAAA",
    }));
    const r = auditBuild(dir);
    assert.equal(r.ok, true);
    assert.equal(r.maps_found, 1);
    assert.ok(r.findings.some((f) => f.kind === "external_sourcemap"));
    assert.ok(r.findings.some((f) => f.kind === "sources_content_leak"));
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});
